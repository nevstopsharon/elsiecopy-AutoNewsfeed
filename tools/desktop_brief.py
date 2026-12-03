"""为 Windows 发送端生成本期 PDF。由 desktop-brief.yml 调用。"""
import base64
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from html import escape
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from trendradar.__main__ import NewsAnalyzer
from trendradar.core.loader import load_config

# 用户配置区。采集来源、筛选和 AI 提示词沿用 config/。
TITLE = "热点资讯"
BEIJING = timezone(timedelta(hours=8))
OUT = Path("delivery/brief.bin")


def printable(source, label, stamp):
    soup = BeautifulSoup(source, "html.parser")
    region = soup.select_one(".content")
    if region is None:
        raise ValueError("未找到新版报告正文。")
    titles = ".news-title,.new-item-title,.rss-title,.search-title"
    headings = (".word-name,.feed-name,.standalone-name,.search-topic-name,.new-source-title,"
                ".rss-section-title,.new-section-title,.standalone-section-title,.search-section-title,"
                ".ai-section-title,.ai-block-title")
    parts = []
    count = 0
    for node in region.select(f"{headings},{titles},.ai-block-content,.search-snippet"):
        classes = set(node.get("class", []))
        text = node.get_text(" ", strip=True)
        if not text:
            continue
        if classes.intersection({"news-title", "new-item-title", "rss-title", "search-title"}):
            anchor = node.find("a", href=True)
            url = anchor["href"] if anchor else ""
            link = escape(text)
            if urlsplit(url).scheme.lower() in ("http", "https"):
                link = f'<a href="{escape(url, quote=True)}">{link}</a>'
            item = node.find_parent(class_=["news-item", "rss-item", "new-item", "search-item"])
            source_name = item.select_one(".source-name,.rss-author,.search-site") if item else None
            source_label = escape(source_name.get_text(" ", strip=True)) if source_name else ""
            parts.append(f'<p class="story">{link} <small>{source_label}</small></p>')
            count += 1
        elif classes.intersection({"ai-block-content", "search-snippet"}):
            body = escape(node.get_text("\n", strip=True))
            parts.append(f'<p class="body">{body}</p>')
        else:
            parts.append(f"<h2>{escape(text)}</h2>")
    if not count:
        raise ValueError("本期没有可发送的资讯条目。")
    css = """@page{size:148mm 210mm;margin:13mm}body{font:12pt/1.57 'Noto Sans CJK SC','Microsoft YaHei',sans-serif;color:#182328}
    h1{font-size:22pt;margin:0}header{border-bottom:2pt solid #235a54;padding-bottom:8pt}
    h2{font-size:14pt;color:#235a54;break-after:avoid;margin:13pt 0 4pt}p{margin:5pt 0}
    .story{break-inside:avoid;border-bottom:.4pt solid #dce5e2;padding-bottom:4pt}a{color:#173c53;text-decoration:none}
    .body{white-space:pre-line}small,header p{color:#546564;font-size:9pt}"""
    return (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{TITLE} {label}</title>'
            f'<style>{css}</style><header><h1>{TITLE} · {label}</h1><p>{stamp:%Y-%m-%d %H:%M} 北京时间'
            f'　|　{count} 条资讯</p></header>{"".join(parts)}</html>'), count


def main():
    edition = os.environ.get("EDITION", "preview")
    label = {"09": "早报", "18": "晚报", "preview": "预览"}[edition]
    stamp = datetime.now(BEIJING)
    artifact = f"desktop-brief-{stamp:%Y-%m-%d}-{edition}"
    key = base64.b64decode(os.environ["DESKTOP_BRIEF_KEY"], validate=True)
    if len(key) != 32:
        raise ValueError("DESKTOP_BRIEF_KEY 尚未配置为本机生成的 32 字节密钥。")
    # 沿用上游生成与翻译流程。本工作流专供私聊，其他渠道仍由原工作流负责。
    with open(os.devnull, "w", encoding="utf-8") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
        cfg = load_config()
        cfg["ENABLE_NOTIFICATION"] = False
        cfg["STORAGE"]["FORMATS"]["HTML"] = True
        before = {p: p.stat().st_mtime_ns for p in Path("output/html/latest").glob("*.html")}
        NewsAnalyzer(cfg).run()
    fresh = [p for p in Path("output/html/latest").glob("*.html") if before.get(p) != p.stat().st_mtime_ns]
    if len(fresh) != 1:
        raise RuntimeError("本次采集未生成唯一的新报告，请检查数据源和存储配置。")
    page, count = printable(fresh[0].read_text(encoding="utf-8"), label, stamp)
    with TemporaryDirectory() as temp:
        html = Path(temp) / "brief.html"
        pdf = Path(temp) / "brief.pdf"
        html.write_text(page, encoding="utf-8")
        chrome = shutil.which("google-chrome") or shutil.which("chromium")
        if not chrome:
            raise FileNotFoundError("生成 PDF 需要 Chrome 或 Chromium。")
        subprocess.run([chrome, "--headless", "--disable-gpu", "--no-pdf-header-footer",
                        f"--user-data-dir={Path(temp) / 'profile'}", f"--print-to-pdf={pdf}",
                        html.as_uri()], check=True, timeout=90, capture_output=True)
        raw = pdf.read_bytes()
        if not raw.startswith(b"%PDF-") or len(raw) < 1024:
            raise ValueError("浏览器未生成有效的 PDF。")
    nonce = os.urandom(12)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_bytes(nonce + AESGCM(key).encrypt(nonce, raw, artifact.encode("ascii")))
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"artifact={artifact}\n")
    print(f"{count} 条资讯已生成 PDF 并加密。输出文件：{OUT.resolve()}")


if __name__ == "__main__":
    main()
