import os, re, time, base64, logging
import requests
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

app = App(token=os.environ["SLACK_BOT_TOKEN"])

TIDAL_RE = re.compile(
    r"https?://(?:listen\.|www\.)?tidal\.com/(?:browse/)?(track|album)/(\d+)", re.I
)
COUNTRY = os.environ.get("COUNTRY_CODE", "KR")


class Token:
    """client_credentials 토큰 캐시"""

    def __init__(self, url, cid, secret):
        self.url, self.cid, self.secret = url, cid, secret
        self.value, self.exp = None, 0

    def get(self):
        if self.value and time.time() < self.exp - 30:
            return self.value
        auth = base64.b64encode(f"{self.cid}:{self.secret}".encode()).decode()
        r = requests.post(
            self.url,
            headers={"Authorization": f"Basic {auth}"},
            data={"grant_type": "client_credentials"},
            timeout=10,
        )
        r.raise_for_status()
        j = r.json()
        self.value, self.exp = j["access_token"], time.time() + j.get("expires_in", 3600)
        return self.value


tidal_tok = Token(
    "https://auth.tidal.com/v1/oauth2/token",
    os.environ["TIDAL_CLIENT_ID"],
    os.environ["TIDAL_CLIENT_SECRET"],
)
spotify_tok = Token(
    "https://accounts.spotify.com/api/token",
    os.environ["SPOTIFY_CLIENT_ID"],
    os.environ["SPOTIFY_CLIENT_SECRET"],
)


def tidal_meta(kind, tid):
    """Tidal OpenAPI v2로 메타데이터 조회 -> dict(title, artist, isrc/upc)"""
    h = {
        "Authorization": f"Bearer {tidal_tok.get()}",
        "Accept": "application/vnd.api+json",
    }
    r = requests.get(
        f"https://openapi.tidal.com/v2/{kind}s/{tid}",
        params={"countryCode": COUNTRY, "include": "artists"},
        headers=h,
        timeout=10,
    )
    r.raise_for_status()
    j = r.json()
    a = j["data"]["attributes"]
    artist = next(
        (i["attributes"]["name"] for i in j.get("included", []) if i["type"] == "artists"),
        "",
    )
    return {
        "title": a.get("title", ""),
        "artist": artist,
        "isrc": a.get("isrc"),
        "upc": a.get("barcodeId"),
    }


def spotify_search(kind, meta):
    h = {"Authorization": f"Bearer {spotify_tok.get()}"}

    def q(query):
        r = requests.get(
            "https://api.spotify.com/v1/search",
            params={"q": query, "type": kind, "limit": 1},
            headers=h,
            timeout=10,
        )
        r.raise_for_status()
        items = r.json()[f"{kind}s"]["items"]
        return items[0]["external_urls"]["spotify"] if items else None

    exact = meta.get("isrc") if kind == "track" else meta.get("upc")
    field = "isrc" if kind == "track" else "upc"
    if exact:
        url = q(f"{field}:{exact}")
        if url:
            return url, True
    text = f'{"track" if kind == "track" else "album"}:"{meta["title"]}" artist:"{meta["artist"]}"'
    return q(text), False


@app.event("message")
def on_message(event, client, say):
    if event.get("bot_id") or event.get("subtype"):
        return
    text = event.get("text", "")
    lines = []
    for kind, tid in dict.fromkeys(m.groups() for m in TIDAL_RE.finditer(text)):
        kind = kind.lower()
        try:
            meta = tidal_meta(kind, tid)
            url, exact = spotify_search(kind, meta)
        except Exception:
            log.exception("convert failed: %s %s", kind, tid)
            continue
        if url:
            label = f'{meta["artist"]} - {meta["title"]}'
            lines.append(f"{url}" + ("" if exact else f"  _(유사 매칭: {label})_"))
        else:
            lines.append(f'Spotify에서 못 찾았어요: {meta["artist"]} - {meta["title"]}')
    if lines:
        say(text="\n".join(lines), thread_ts=event.get("thread_ts") or event["ts"])


if __name__ == "__main__":
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()
