#!/usr/bin/env python3
"""Resolve configured public/authorized live sources and publish static API files."""
from __future__ import annotations
import hashlib, json, os, re, sys, time
import urllib.parse  # 【新增】用于解密 URL 参数
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "api"
CONFIG = ROOT / "config" / "channels.json"
TIMEOUT = 18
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
    """校验链接是否有效"""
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
    patterns = [
        r'''["']((?:https?:)?//[^"'\\\s<>]+?\.m3u8(?:\?[^"'\\\s<>]*)?)["']''',
        r'''["'](/[^"'\\\s<>]+?\.m3u8(?:\?[^"'\\\s<>]*)?)["']''',
    ]
    found = []
    for pattern in patterns:
        for match in re.findall(pattern, text, flags=re.I):
            raw = match if isinstance(match, str) else match[0]
            url = urljoin(base_url, raw.replace("\\/", "/"))
            if url.startswith(("http://", "https://")) and url not in found:
                found.append(url)
    return found


def resolve_cctv_with_playwright(channel: dict) -> tuple[str | None, str]:
    """终极方案：使用无头浏览器拦截网络请求抓取 m3u8"""
    page_url = channel["page_url"]
    m3u8_urls = []
    
    print(f"[DEBUG] Launching Playwright for: {page_url}")
    
    browser = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=HEADERS["User-Agent"],
                viewport={"width": 1920, "height": 1080}
            )
            page = context.new_page()
            
            # 【核心升级】监听响应，如果是统计接口，直接从中解密提取真链接！
            def handle_response(response):
                url = response.url
                if ".m3u8" in url:
                    if "p.data.cctv.com" in url:
                        # 提取 gokey 参数里的 streamUrl
                        parsed = urllib.parse.urlparse(url)
                        query_params = urllib.parse.parse_qs(parsed.query)
                        gokey = query_params.get('gokey', [''])[0]
                        if gokey:
                            # gokey 是 URL 编码过的，先解码，再当作普通 URL 参数解析
                            decoded_gokey = urllib.parse.unquote(gokey)
                            gokey_dict = urllib.parse.parse_qs(decoded_gokey)
                            real_url = gokey_dict.get('streamUrl', [None])[0]
                            if real_url and ".m3u8" in real_url:
                                print(f"[DEBUG] Extracted real URL from p.data: {real_url[:100]}...")
                                m3u8_urls.append(real_url)
                    else:
                        print(f"[DEBUG] Intercepted valid m3u8: {url[:100]}...")
                        m3u8_urls.append(url)

            page.on("response", handle_response)
            
            try:
                page.goto(page_url, wait_until="domcontentloaded", timeout=15000)
            except Exception as e:
                print(f"[DEBUG] Page goto timeout, but continuing...")
                
            # 【修改点】多等 3 秒（总共等 8 秒），给加载慢的频道一点机会
            page.wait_for_timeout(8000)
            
    except Exception as exc:
        print(f"[DEBUG] Playwright error: {exc}")
        return None, f"Playwright error: {str(exc)[:120]}"
    finally:
        if browser:
            try:
                browser.close()
            except:
                pass

    # 去重
    m3u8_urls = list(dict.fromkeys(m3u8_urls))
    print(f"[DEBUG] Total intercepted valid m3u8 URLs: {len(m3u8_urls)}")
    
    if m3u8_urls:
        # 优先挑选包含 index.m3u8 或 main.m3u8 的纯净视频流主播放列表
        for url in m3u8_urls:
            if "index.m3u8" in url or "main.m3u8" in url:
                return url, "ok"
        # 如果没找到，随便返回第一个拦截到的
        return m3u8_urls[0], "ok"
            
    return None, "Playwright found no valid m3u8 requests"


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
                # 改用 Playwright 处理
                url, error = resolve_cctv_with_playwright(channel)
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
