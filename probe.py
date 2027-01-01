import json, os, sys, time, uuid, base64
import requests

BASE = "https://ltqwkmhsfdqaaivuhexf.supabase.co"
KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Imx0cXdrbWhzZmRxYWFpdnVoZXhmIiwicm9sZSI6ImFub24iLCJpYXQiOjE3NzU2ODA5NjcsImV4cCI6MjA5MTI1Njk2N30.FHMCDsbZ93OU7OBccPcG3ixXqcgdukK_b0Yo_eFO6EQ"


def headers(token):
    return {"apikey": KEY, "Authorization": "Bearer " + token, "Content-Type": "application/json"}


def main():
    token = os.environ.get("TOKEN", "").strip()
    refresh = os.environ.get("REFRESH_TOKEN", "").strip()
    if refresh:
        rr = requests.post(BASE + "/auth/v1/token", headers={"apikey": KEY, "Content-Type": "application/json"}, params={"grant_type": "refresh_token"}, json={"refresh_token": refresh}, timeout=30)
        print("refresh", rr.status_code, flush=True)
        if rr.status_code == 200:
            rj = rr.json()
            token = rj["access_token"]
            refresh = rj.get("refresh_token", refresh)

    if token:
        ur = requests.get(BASE + "/auth/v1/user", headers=headers(token), timeout=20)
        print("user", ur.status_code, ur.text[:200], flush=True)
        if ur.status_code != 200:
            token = ""
    if not token:
        r = requests.post(BASE + "/auth/v1/signup", headers={"apikey": KEY, "Content-Type": "application/json"}, json={}, timeout=30)
        j = r.json()
        token = j["access_token"]
        uid = j["user"]["id"]
        print("anon signup uid", uid, flush=True)
    else:
        try:
            uid = ur.json()["id"]
        except Exception:
            uid = None
    if refresh:
        print("REFRESH_OUT", refresh, flush=True)
    h = headers(token)

    # Profile
    pr = requests.get(BASE + "/rest/v1/profiles", headers=h, params={"id": "eq." + uid, "select": "*"}, timeout=20)
    print("profile0", pr.status_code, pr.text[:600], flush=True)

    nclaims = int(os.environ.get("CLAIMS", "4"))
    for i in range(nclaims):
        fp = uuid.uuid4().hex[:16]
        cr = requests.post(BASE + "/functions/v1/claim-initial-credits", headers=h, json={"platform": "android", "deviceFingerprint": fp, "supportsFreeVideo": False}, timeout=25)
        print("claim", i, cr.status_code, cr.text[:160], flush=True)

    if os.environ.get("CLAIM_REVIEW", "1") == "1":
        for fn in ["claim-reviewer-access", "claim-subscription"]:
            rr = requests.post(BASE + "/functions/v1/" + fn, headers=h, json={}, timeout=25)
            print(fn, rr.status_code, rr.text[:300], flush=True)

    pr = requests.get(BASE + "/rest/v1/profiles", headers=h, params={"id": "eq." + uid, "select": "*"}, timeout=20)
    print("profile1", pr.status_code, pr.text[:600], flush=True)

    fp = uuid.uuid4().hex[:16]
    fv = requests.post(BASE + "/functions/v1/free-video", headers=h, json={"action": "start", "platform": "android", "deviceFingerprint": fp, "deviceCountry": "US"}, timeout=25)
    print("free-video", fv.status_code, fv.text[:300], flush=True)

    model = os.environ.get("MODEL", "seedance25")
    duration = int(os.environ.get("DURATION", "4"))
    resolution = os.environ.get("RESOLUTION", "480p")
    credits = int(os.environ.get("CREDITS", "80"))
    mode = os.environ.get("MODE", "text")
    prompt = os.environ.get("PROMPT", "A red fox running through snowy pine forest at golden sunrise, cinematic")
    extra = json.loads(os.environ.get("EXTRA", "{}") or "{}")

    body = {
        "supportsPreview": True,
        "expectedCredits": credits,
        "expectedMediaKind": "video",
        "requestId": str(uuid.uuid4()),
        "prompt": prompt,
        "mode": mode,
        "model": model,
        "allowFaces": False,
        "ultraMode": False,
        "webSearch": False,
        "duration": duration,
        "resolution": resolution,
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
    body.update(extra)
    for k in [x.strip() for x in os.environ.get("DROP", "").split(",") if x.strip()]:
        body.pop(k, None)
    print("BODY", json.dumps(body), flush=True)
    gr = requests.post(BASE + "/functions/v1/generate-video", headers=h, json=body, timeout=60)
    print("gen", gr.status_code, gr.text[:1500], flush=True)
    try:
        gid = gr.json().get("generationId")
    except Exception:
        gid = None
    if gid:
        deadline = time.time() + 900
        while time.time() < deadline:
            time.sleep(6)
            p = requests.post(BASE + "/functions/v1/poll-generation", headers=h, json={"generationId": gid}, timeout=30)
            try:
                pj = p.json()
            except Exception:
                pj = {"raw": p.text[:200]}
            print("poll", p.status_code, json.dumps(pj)[:500], flush=True)
            if pj.get("status") in ("completed", "failed", "error"):
                break
    print("profile_final", requests.get(BASE + "/rest/v1/profiles", headers=h, params={"id": "eq." + uid, "select": "*"}, timeout=20).text[:600], flush=True)


if __name__ == "__main__":
    main()
