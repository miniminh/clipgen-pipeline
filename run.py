import base64
import concurrent.futures
import json
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path

import requests

BASE = "https://ltqwkmhsfdqaaivuhexf.supabase.co"
KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Imx0cXdrbWhzZmRxYWFpdnVoZXhmIiwicm9sZSI6ImFub24iLCJpYXQiOjE3NzU2ODA5NjcsImV4cCI6MjA5MTI1Njk2N30.FHMCDsbZ93OU7OBccPcG3ixXqcgdukK_b0Yo_eFO6EQ"
OUT = Path("out")

# Dancr free-video template request (h3lite, 4s, 480p, 9:16, no reference audio).
VIDEO_RATE_PER_SEC = 3
DURATION = 4
EXPECTED_CREDITS = 12
RATE_INTERVAL = float(os.environ.get("RATE_INTERVAL", "0") or "0")
_rate_lock = threading.Lock()
_last_gen_time = 0.0


def pace_generate():
    """Space out generate submissions to avoid upstream Replicate 429s."""
    global _last_gen_time
    if RATE_INTERVAL <= 0:
        return
    with _rate_lock:
        wait = RATE_INTERVAL - (time.time() - _last_gen_time)
        if wait > 0:
            time.sleep(wait)
        _last_gen_time = time.time()


def headers(token):
    return {
        "apikey": KEY,
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
    }


def signup():
    r = requests.post(
        BASE + "/auth/v1/signup",
        headers={"apikey": KEY, "Content-Type": "application/json"},
        json={},
        timeout=30,
    )
    r.raise_for_status()
    j = r.json()
    return j["access_token"], j["refresh_token"], j["user"]["id"]


def claim_credits(token, n_claims):
    h = headers(token)
    ok = 0
    fails = 0
    for i in range(n_claims):
        fp = uuid.uuid4().hex
        try:
            r = requests.post(
                BASE + "/functions/v1/claim-initial-credits",
                headers=h,
                json={
                    "platform": "android",
                    "deviceFingerprint": fp,
                    "supportsFreeVideo": False,
                },
                timeout=25,
            )
            if r.status_code == 200 and r.json().get("granted"):
                ok += 1
            else:
                fails += 1
                print(f"claim {i} -> {r.status_code} {r.text[:160]}", flush=True)
        except Exception as e:
            fails += 1
            print(f"claim {i} err {str(e)[:100]}", flush=True)
    print(f"claims ok={ok} fails={fails}", flush=True)
    return ok


def get_balance(token, uid):
    try:
        r = requests.get(
            BASE + "/rest/v1/profiles",
            headers=headers(token),
            params={"id": "eq." + uid, "select": "credit_balance"},
            timeout=20,
        )
        return r.json()[0].get("credit_balance")
    except Exception:
        return None


def start_free_video(token, fp):
    r = requests.post(
        BASE + "/functions/v1/free-video",
        headers=headers(token),
        json={
            "action": "start",
            "platform": "android",
            "deviceFingerprint": fp,
            "deviceCountry": "US",
        },
        timeout=25,
    )
    try:
        j = r.json()
    except Exception:
        j = {}
    return r.status_code, j, r.text[:200]


def generate(token, prompt, fp):
    body = {
        "supportsPreview": True,
        "expectedCredits": EXPECTED_CREDITS,
        "expectedMediaKind": "video",
        "requestId": str(uuid.uuid4()),
        "prompt": prompt,
        "mode": "template",
        "model": "h3lite",
        "allowFaces": False,
        "ultraMode": False,
        "webSearch": False,
        "duration": DURATION,
        "resolution": "480p",
        "aspectRatio": "9:16",
        "generateAudio": True,
        "images": [],
        "referenceVideos": [],
        "referenceAudios": [],
        "inputVideoDuration": 0,
        "firstLastFrame": False,
        "deviceCountry": "US",
        "fingerprint": fp,
    }
    r = requests.post(
        BASE + "/functions/v1/generate-video",
        headers=headers(token),
        json=body,
        timeout=45,
    )
    return r.status_code, r.text[:300]


def poll(token, gid):
    r = requests.post(
        BASE + "/functions/v1/poll-generation",
        headers=headers(token),
        json={"generationId": gid},
        timeout=25,
    )
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {"status": "error", "raw": r.text[:200]}


def download(url, path):
    r = requests.get(url, timeout=120, stream=True)
    r.raise_for_status()
    with open(path, "wb") as f:
        for chunk in r.iter_content(1024 * 256):
            if chunk:
                f.write(chunk)
    return path.stat().st_size


def run_one(idx, prompt, token, timeout_s=1200):
    last_err = None
    for attempt in range(1, 13):
        fp = uuid.uuid4().hex[:16]
        try:
            st, j, raw = start_free_video(token, fp)
        except Exception as e:
            last_err = "start err " + str(e)[:150]
            time.sleep(2)
            continue
        if st != 200 or not j.get("eligible"):
            last_err = f"start {st} {raw}"
            # US runner should be eligible; brief backoff
            time.sleep(2)
            continue
        pace_generate()
        try:
            st, raw = generate(token, prompt, fp)
        except Exception as e:
            last_err = "gen err " + str(e)[:150]
            time.sleep(2)
            continue
        if st != 200:
            last_err = f"gen {st} {raw}"
            # Upstream 502/429: respect retry_after, otherwise backoff briefly.
            sleep_s = 3
            if "throttled" in raw or "429" in raw or "rate limit" in raw:
                m = re.search(r"retry_after\D{0,12}(\d+)", raw)
                sleep_s = (int(m.group(1)) + 2) if m else 8
                print(f"[{idx}] throttled; sleeping {sleep_s}s", flush=True)
            time.sleep(sleep_s)
            continue
        try:
            gid = json.loads(raw)["generationId"]
        except Exception:
            last_err = "bad gen json " + raw
            continue
        print(f"[{idx}] submitted {gid}", flush=True)
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            time.sleep(5)
            try:
                pst, pj = poll(token, gid)
            except Exception as e:
                last_err = "poll err " + str(e)[:120]
                continue
            status = pj.get("status")
            if status == "completed" and pj.get("outputUrl"):
                url = pj["outputUrl"]
                path = OUT / f"clip_{idx:04d}.mp4"
                try:
                    size = download(url, path)
                except Exception as e:
                    last_err = "download err " + str(e)[:120]
                    time.sleep(3)
                    continue
                print(f"[{idx}] done {gid} {size} bytes", flush=True)
                return {
                    "index": idx,
                    "prompt": prompt,
                    "generationId": gid,
                    "url": url,
                    "file": str(path),
                    "bytes": size,
                }
            if status in ("failed", "error", "canceled"):
                last_err = f"poll {status} {str(pj)[:200]}"
                break
        else:
            last_err = "poll timeout"
    print(f"[{idx}] FAILED {last_err}", flush=True)
    return {"index": idx, "prompt": prompt, "error": last_err}


def main():
    job_id = os.environ.get("JOB_ID", "job")
    concurrency = int(os.environ.get("CONCURRENCY", "8"))
    prompts_b64 = os.environ.get("PROMPTS_B64", "").strip()
    if prompts_b64:
        prompts_b64 = prompts_b64 + "=" * (-len(prompts_b64) % 4)
        prompts = json.loads(base64.urlsafe_b64decode(prompts_b64).decode("utf-8"))
    else:
        prompts = json.loads(Path("prompts.json").read_text())
    n = len(prompts)
    print(f"job={job_id} prompts={n} concurrency={concurrency}", flush=True)

    OUT.mkdir(exist_ok=True)
    token, refresh, uid = signup()
    print(f"user={uid}", flush=True)

    # 50 credits per unique fingerprint. Over-claim to cover retries and batch overhead.
    claims = (n * EXPECTED_CREDITS + 250 + 49) // 50
    claim_credits(token, claims)
    print(f"balance={get_balance(token, uid)}", flush=True)

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as ex:
        futs = {
            ex.submit(run_one, i, p, token): i for i, p in enumerate(prompts)
        }
        for fut in concurrent.futures.as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as e:
                i = futs[fut]
                print(f"[{i}] worker exception {str(e)[:200]}", flush=True)
                results.append({"index": i, "prompt": prompts[i], "error": str(e)[:200]})
            # Periodically persist progress
            manifest = sorted(results, key=lambda x: x["index"])
            (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2))

    results.sort(key=lambda x: x["index"])
    (OUT / "manifest.json").write_text(json.dumps(results, indent=2))
    ok = sum(1 for x in results if x.get("file"))
    failed = n - ok
    print(f"SUMMARY ok={ok} failed={failed} balance={get_balance(token, uid)}", flush=True)
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
