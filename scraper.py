#!/usr/bin/env python3
"""Pantau views dan bookmarks komik. Dijalankan tiap 30 menit lewat GitHub Actions.

Hasil ditambahkan (bukan ditimpa) ke:
  data/series.csv    -> rank, rating, bookmarks, total views per series
  data/chapters.csv  -> views per chapter
"""
import csv
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# ===================== DAFTAR YANG DIPANTAU =====================
# Tambah komik/situs baru di sini. "site" menentukan adapter yang dipakai.
SERIES = [
    {
        "site": "voratoon",
        "slug": "sensen-senki",
        "url": "https://voratoon.co/series/sensen-senki",
    },
]
# ================================================================

DATA_DIR = Path("data")
DEBUG_DIR = Path("debug")
UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)

NUM = r"\d[\d.,]*[KkMm]?"


def to_number(s):
    """'1.8K' -> (1800, False); '77' -> (77, True). False = angka dibulatkan."""
    s = s.strip().replace(",", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KkMm]?)", s)
    if not m:
        return None, False
    unit = m.group(2).upper()
    mult = {"K": 1_000, "M": 1_000_000}.get(unit, 1)
    return int(round(float(m.group(1)) * mult)), unit == ""


def value_before_label(lines, label):
    """Cari baris berisi label (mis. 'Bookmarks'), kembalikan baris tepat di atasnya."""
    for i, line in enumerate(lines):
        if line.lower() == label.lower() and i > 0:
            return lines[i - 1]
    return None


def parse_voratoon(text):
    """Ambil data dari teks halaman series VoraToon."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    m = re.search(r"RANK\s*#\s*(\d+)", text, re.I)
    rank = int(m.group(1)) if m else None

    rating_raw = value_before_label(lines, "Rating")
    rating = None
    if rating_raw and re.fullmatch(r"\d+(?:\.\d+)?", rating_raw):
        rating = float(rating_raw)

    views_raw = value_before_label(lines, "Total Views")
    total_views, _ = to_number(views_raw) if views_raw else (None, False)

    bm_raw = value_before_label(lines, "Bookmarks")
    bookmarks, _ = to_number(bm_raw) if bm_raw else (None, False)

    chapters = {}
    for i, line in enumerate(lines):
        # Kasus 1: "Chapter 7  77  19 hari lalu" dalam satu baris
        m = re.match(rf"^Chapter\s+(\d+(?:\.\d+)?)\s+({NUM})\b", line, re.I)
        if m:
            ch, raw = m.group(1), m.group(2)
        else:
            # Kasus 2: nama chapter di satu baris, views di baris berikutnya
            m = re.match(r"^Chapter\s+(\d+(?:\.\d+)?)\b", line, re.I)
            if not m:
                continue
            ch, raw = m.group(1), None
            for nxt in lines[i + 1 : i + 4]:
                if re.fullmatch(NUM, nxt):
                    raw = nxt
                    break
            if raw is None:
                continue
        views, exact = to_number(raw)
        if views is not None and ch not in chapters:
            chapters[ch] = (views, exact)

    return {
        "rank": rank,
        "rating": rating,
        "total_views_text": views_raw,
        "total_views_approx": total_views,
        "bookmarks": bookmarks,
        "chapters": chapters,
    }


ADAPTERS = {"voratoon": parse_voratoon}


def fetch_page(url):
    """Buka halaman dengan browser headless, kembalikan (judul, teks)."""
    from playwright.sync_api import sync_playwright

    DEBUG_DIR.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, args=["--disable-blink-features=AutomationControlled"]
        )
        ctx = browser.new_context(
            user_agent=UA,
            locale="id-ID",
            timezone_id="Asia/Makassar",
            viewport={"width": 412, "height": 915},
        )
        page = ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        try:
            page.wait_for_selector("text=Bookmarks", timeout=30_000)
        except Exception:
            pass  # lanjut; validasi di bawah yang memutuskan gagal atau tidak
        # scroll supaya daftar chapter ikut termuat
        for _ in range(6):
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(700)
        title = page.title()
        text = page.inner_text("body")
        (DEBUG_DIR / "last.txt").write_text(f"{title}\n\n{text}", encoding="utf-8")
        page.screenshot(path=str(DEBUG_DIR / "last.png"), full_page=True)
        browser.close()
    return title, text


def append_rows(path, header, rows):
    DATA_DIR.mkdir(exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerows(rows)


def main():
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    failed = 0

    for s in SERIES:
        tag = f'{s["site"]}/{s["slug"]}'
        try:
            parse = ADAPTERS[s["site"]]
            title, text = fetch_page(s["url"])
            data = parse(text)

            if data["bookmarks"] is None or not data["chapters"]:
                preview = " | ".join(text.split())[:400]
                raise RuntimeError(
                    "Data tidak ditemukan (kemungkinan diblokir atau struktur "
                    f"halaman berubah). Judul halaman: {title!r}. Isi: {preview}"
                )

            ch = data["chapters"]
            append_rows(
                DATA_DIR / "series.csv",
                [
                    "timestamp_utc", "site", "slug", "rank", "rating",
                    "total_views_text", "total_views_approx", "bookmarks",
                    "chapter_count", "chapter_views_sum",
                ],
                [[
                    now, s["site"], s["slug"], data["rank"], data["rating"],
                    data["total_views_text"], data["total_views_approx"],
                    data["bookmarks"], len(ch), sum(v for v, _ in ch.values()),
                ]],
            )
            append_rows(
                DATA_DIR / "chapters.csv",
                ["timestamp_utc", "site", "slug", "chapter", "views", "views_exact"],
                [
                    [now, s["site"], s["slug"], c, v, int(exact)]
                    for c, (v, exact) in sorted(ch.items(), key=lambda kv: float(kv[0]))
                ],
            )
            print(
                f"OK {tag}: bookmarks={data['bookmarks']} rank={data['rank']} "
                f"chapters={len(ch)} views_sum={sum(v for v, _ in ch.values())}"
            )
        except Exception as e:  # satu situs gagal tidak menghentikan yang lain
            failed += 1
            print(f"GAGAL {tag}: {e}", file=sys.stderr)

    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
