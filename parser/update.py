#!/usr/bin/env python3
"""Resolve configured public/authorized live sources and publish static API files."""
from __future__ import annotations
import hashlib, json, os, re, sys, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "api"
CONFIG = ROOT / "config" / "channels.json"
TIMEOUT = 18
# 伪装成正常浏览器
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def safe_id(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9_-]", "", value or "")
    if not value:
        raise ValueError("channel id must contain letters, digits, _ or -")
    return value


def looks_like_m3u8(url: str) -> bool:
    return ".m3u8" in url.lower() or ".m3u" in url.lower()


def validate_stream(url: str) -> tuple[bool, str]:
    """Fetch a small response and confirm it looks like an HLS playlist."""
    try:
        req_headers = {}
        if "cctv" in url or "kcdnvip" in url or "cntv" in url:
            req_headers["Referer"] = "https://tv.cctv.com/"
            req_headers["Origin"] = "https://tv.cctv.com"
            
        r = SESSION.get(url, headers=req_headers, timeout=TIMEOUT, stream=True, allow_redirects=True)
        try:
            if r.status_code != 200:
                return False, f"HTTP {r.status_code}"
            chunk = next(r.iter_content(4096), b"")
            text = chunk.decode("utf-8", "ignore").lstrip("\ufeff\r\n \t")
            if "#EXTM3U" not in text[:1024]:
                return False, "response is not an HLS playlist"
            return True, "ok"
        finally:
            r.close()
    except requests.RequestException as exc:
        return False, str(exc)[:240]


def extract_candidates(text: str, base_url: str) -> list[str]:
    # Collect absolute/relative HLS URLs embedded in HTML or inline JavaScript.
    patterns = [
        r'''["']((?:https?:)?//[^"'\\\s<>]+?\.m3u8(?:\?[^"'\\\s<>]*)?)["']''',
        r'''["'](/[^"'\\\s<>]+?\.m3u8(?:\?[^"'\\\s<>]*)?)["']''',
        r'''(?:https?:)?//[^\s"'<>\\]+?\.m3u8(?:\?[^\s"'<>\\]*)?''',
    ]
    found = []
    for pattern in patterns:
        for match in re.findall(pattern, text, flags=re.I):
            raw = match if isinstance(match, str) else match[0]
            url = urljoin(base_url, raw.replace("\\/", "/"))
            if url.startswith(("http://", "https://")) and url not in found:
                found.append(url)
    return found


def extract_pids(text: str) -> list[str]:
    """【优化点】Extract CNTV identifiers, targeting 32-char hex strings commonly used as GUIDs."""
    patterns = [
        r'''var\s+guid\s*=\s*["']([\da-fA-F]{32})["']''',
        r'''videoCenterId\s*[:=]\s*["']([\da-fA-F]{32})["']''',
        r'''["'](?:guid|pid)["']\s*:\s*["']([\da-fA-F]{32})["']''',
        r'''(?:guid|pid)\s*[:=]\s*["']([0-9a-fA-F]{32})["']''',
        r'''["']([0-9a-fA-F]{32})["']''', # 暴力匹配被引号包裹的 32 位十六进制字符
    ]
    found = []
    for pattern in patterns:
        matches = re.findall(pattern, text, flags=re.I)
        for m in matches:
            found.append(m.lower())
            
    # 过滤掉明显不是 PID 的（比如全 0，或者静态文件 MD5）
    # 央视的 PID 通常以特定字符开头或有一定规律，这里简单做一个去重和长度校验
    valid_pids = [p for p in dict.fromkeys(found) if len(p) == 32]
    return valid_pids


def resolve_cntv_pid(pid: str) -> list[str]:
    """Call CNTV's video-info endpoint using its commonly required query fields."""
    endpoint = "https://vdn.apps.cntv.cn/api/getHttpVideoInfo.do"
    tsp = str(int(time.time()))
    vn = "2049"
    uid = "826D8646DEBBFD97A82D23CAE45A55BE"
    secret = "47899B86370B879139C08EA3B5E88267"
    vc = hashlib.md5((tsp + vn + secret + uid).encode("utf-8")).hexdigest()
    params = {
        "pid": pid, "client": "flash", "im": "0", "tsp": tsp,
        "vn": vn, "vc": vc, "uid": uid, "wlan": "",
    }
    headers = {
        "Referer": "https://tv.cctv.com/",
        "Origin": "https://tv.cctv.com",
        "Accept": "application/json, text/plain, */*",
    }
    r = SESSION.get(endpoint, params=params, headers=headers, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()

    candidates = []

    def walk(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                key_lower = key.lower()
                if (key_lower in {"hls_url", "hls_h5e_url", "hlsurl", "url"}
                        and isinstance(value, str) and looks_like_m3u8(value)):
                    candidates.append(value)
                else:
                    walk(value)
        elif isinstance(obj, list):
            for value in obj:
                walk(value)

    walk(data)
    return list(dict.fromkeys(candidates))


def resolve_cctv_page(channel: dict) -> tuple[str | None, str]:
    page = channel["page_url"]
    headers = {
        "Referer": "https://tv.cctv.com/",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    print(f"[DEBUG] Fetching page: {page}")
    r = SESSION.get(page, headers=headers, timeout=TIMEOUT)
    r.raise_for_status()
    html = r.text

    candidates = extract_candidates(html, r.url)
    pids = extract_pids(html)
    api_errors = []
    
    print(f"[DEBUG] Extracted PIDs from main HTML: {pids}")

    for pid in pids:
        try:
            print(f"[DEBUG] Trying CNTV API with PID: {pid}")
            new_candidates = resolve_cntv_pid(pid)
            if new_candidates:
                print(f"[DEBUG] API returned {len(new_candidates)} URLs for PID {pid}")
            candidates.extend(new_candidates)
        except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
            api_errors.append(f"{pid}: {str(exc)[:120]}")
            print(f"[DEBUG] API Error for PID {pid}: {exc}")

    # The page may include additional player configuration in script tags.
    soup = BeautifulSoup(html, "html.parser")
    script_urls = []
    for script in soup.find_all("script", src=True):
        script_url = urljoin(r.url, script.get("src", ""))
        parsed = urlparse(script_url)
        if parsed.scheme in {"http", "https"} and parsed.netloc.endswith("cctv.com"):
            script_urls.append(script_url)

    for script_url in dict.fromkeys(script_urls):
        try:
            sr = SESSION.get(script_url, headers={"Referer": r.url}, timeout=TIMEOUT)
            sr.raise_for_status()
            script_text = sr.text
            
            script_pids = extract_pids(script_text)
            if script_pids:
                print(f"[DEBUG] Found PIDs in script {script_url}: {script_pids}")
                pids.extend(script_pids)
                for pid in script_pids:
                    try:
                        candidates.extend(resolve_cntv_pid(pid))
                    except Exception as exc:
                        api_errors.append(f"{pid}: {str(exc)[:120]}")

            candidates.extend(extract_candidates(script_text, sr.url))
        except requests.RequestException as exc:
            api_errors.append(f"script: {str(exc)[:120]}")

    for url in dict.fromkeys(candidates):
        ok, reason = validate_stream(url)
        if ok:
            print(f"[DEBUG] Successfully validated URL: {url}")
            return url, "ok"
            
    if not pids and not script_urls and not candidates:
        return None, "no PID/GUID, player script or HLS URL found in page"
    if api_errors and not candidates:
        return None, "CNTV API/script errors: " + "; ".join(api_errors[:2])
    if candidates:
        return None, f"{len(set(candidates))} HLS candidate(s) found but none validated"
    return None, f"no validated HLS URL; PID(s)={len(set(pids))}, player script(s)={len(set(script_urls))}"


def parse_m3u(text: str, base_url: str) -> list[dict]:
    items, name = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            name = line.split(",", 1)[-1].strip() or "Unnamed channel"
        elif line and not line.startswith("#") and name:
            items.append({"name": name, "url": urljoin(base_url, line)})
            name = None
    return items


def load_previous() -> dict:
    path = API / "live.json"
    try:
        return {x["id"]: x for x in json.loads(path.read_text("utf-8")).get("channels", [])}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def main() -> int:
    config = json.loads(CONFIG.read_text("utf-8"))
    previous = load_previous()
    results, failures = [], []
    channels = list(config.get("channels", []))

    for source in config.get("m3u_sources", []):
        try:
            resp = SESSION.get(source["url"], timeout=TIMEOUT)
            resp.raise_for_status()
            for index, item in enumerate(parse_m3u(resp.text, resp.url)):
                channels.append({
                    "id": safe_id(f"{source.get('id','playlist')}-{index+1}"),
                    "name": item["name"], "group": source.get("group", "导入频道"),
                    "kind": "direct", "url": item["url"]
                })
        except Exception as exc:
            failures.append({"source": source.get("id", "playlist"), "error": str(exc)[:240]})

    for channel in channels:
        cid = safe_id(channel["id"])
        url, error = None, "unsupported channel kind"
        try:
            if channel.get("kind") == "cctv_page":
                url, error = resolve_cctv_page(channel)
            elif channel.get("kind") == "direct":
                candidate = channel.get("url", "")
                ok, reason = validate_stream(candidate)
                if ok: url, error = candidate, "ok"
                else: error = reason
            elif channel.get("kind") == "page":
                rr = SESSION.get(channel["page_url"], timeout=TIMEOUT)
                rr.raise_for_status()
                for candidate in extract_candidates(rr.text, rr.url):
                    ok, reason = validate_stream(candidate)
                    if ok: url, error = candidate, "ok"; break
                    error = reason
        except Exception as exc:
            error = str(exc)[:240]

        old = previous.get(cid, {})
        if not url and old.get("url"):
            url = old["url"]
            status = "stale"
        else:
            status = "ok" if url else "error"
        if status == "error":
            failures.append({"id": cid, "name": channel.get("name", cid), "error": error})
        record = {
            "id": cid, "name": channel.get("name", cid),
            "group": channel.get("group", "其他"), "type": "m3u8",
            "url": url, "status": status,
            "source_page": channel.get("page_url"),
            "updated_at": now_iso(), "message": error
        }
        results.append(record)
        if url:
            (API / "channels").mkdir(parents=True, exist_ok=True)
            (API / "channels" / f"{cid}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", "utf-8")
            (API / "url").mkdir(parents=True, exist_ok=True)
            (API / "url" / f"{cid}.txt").write_text(url + "\n", "utf-8")
        else:
            for p in (API / "channels" / f"{cid}.json", API / "url" / f"{cid}.txt"):
                if p.exists(): p.unlink()

    timestamp = now_iso()
    live = {"code": 200, "updated_at": timestamp, "count": len(results), "channels": results}
    (API / "live.json").write_text(json.dumps(live, ensure_ascii=False, indent=2) + "\n", "utf-8")
    status = {"code": 200 if not failures else 207, "updated_at": timestamp,
              "total": len(results), "available": sum(bool(x["url"]) for x in results),
              "failed": failures}
    (API / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", "utf-8")
    lines = ["#EXTM3U"]
    for item in results:
        if item["url"]:
            lines += [f'#EXTINF:-1 group-title="{item["group"]}",{item["name"]}', item["url"]]
    (API / "live.m3u").write_text("\n".join(lines) + "\n", "utf-8")
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    sys.exit(main())
