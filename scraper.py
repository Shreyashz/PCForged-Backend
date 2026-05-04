"""
PCForge Component Scraper
=========================
Pulls real component data from free public sources and POSTs them
to your backend via  POST /api/components/

Sources used (all free, no API key needed):
  - pcpartpicker.com  — public product pages (HTML scrape)
  - freetechsource     — open JSON feed for CPUs/GPUs

Run manually:       python scraper.py
Run on a schedule:  python scraper.py --schedule   (fires every 24 h)

Requires:  pip install requests beautifulsoup4 schedule
"""

import time
import json
import argparse
import logging
from decimal import Decimal
from datetime import datetime, timezone

import requests
import schedule
from bs4 import BeautifulSoup

# ── Config ────────────────────────────────────────────────────────────────────

API_BASE    = "http://localhost:8000"
POST_URL    = f"{API_BASE}/api/components/"
HEADERS  = {"Content-Type": "application/json"}
SESSION  = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0 (compatible; PCForge-Scraper/1.0)"})

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
log = logging.getLogger("scraper")

# ── Helpers ───────────────────────────────────────────────────────────────────

def post_component(data: dict) -> bool:
    """Upsert a single component. Returns True on success."""
    # Strip None values — FastAPI will reject unexpected nulls on some fields
    clean = {k: v for k, v in data.items() if v is not None and k != "specs"}
    try:
        r = SESSION.post(f"{API_BASE}/api/components/", json=clean, timeout=10)
        if r.status_code in (200, 201):
            log.info(f"  ✓ Saved: {clean.get('name', '?')}")
            return True
        log.warning(f"  ✗ Failed ({r.status_code}): {clean.get('name', '?')} — {r.text[:120]}")
        return False
    except Exception as e:
        log.error(f"  ✗ Error posting {clean.get('name', '?')}: {e}")
        return False

def safe_price(text: str) -> float | None:
    """'$349.99' → 349.99"""
    try:
        return float(text.strip().replace("$", "").replace(",", ""))
    except Exception:
        return None


def safe_int(text: str) -> int | None:
    try:
        return int("".join(c for c in text if c.isdigit()))
    except Exception:
        return None

# ── Source 1 — PCPartPicker (HTML scrape) ────────────────────────────────────
# PCPartPicker lists all products with pagination.  Each page is public HTML.

PCPP_CATEGORIES = {
    "CPU":         "https://pcpartpicker.com/products/cpu/#page={}",
    "GPU":         "https://pcpartpicker.com/products/video-card/#page={}",
    "Motherboard": "https://pcpartpicker.com/products/motherboard/#page={}",
    "RAM":         "https://pcpartpicker.com/products/memory/#page={}",
    "Storage":     "https://pcpartpicker.com/products/internal-hard-drive/#page={}",
    "PSU":         "https://pcpartpicker.com/products/power-supply/#page={}",
    "Cooler":      "https://pcpartpicker.com/products/cpu-cooler/#page={}",
    "Case":        "https://pcpartpicker.com/products/case/#page={}",
}

MAX_PAGES = 3          # scrape up to 3 pages per category (~60 products each)
DELAY     = 2.0        # seconds between requests — be polite


def scrape_pcpartpicker_category(component_type: str, url_template: str, max_pages: int = MAX_PAGES):
    log.info(f"Scraping PCPartPicker — {component_type}")
    saved = 0

    for page in range(1, max_pages + 1):
        url = url_template.format(page)
        try:
            resp = SESSION.get(url, timeout=15)
            if resp.status_code != 200:
                log.warning(f"  HTTP {resp.status_code} on {url}")
                break
        except Exception as e:
            log.error(f"  Request error: {e}")
            break

        soup = BeautifulSoup(resp.text, "html.parser")
        rows = soup.select("tr.tr__product")

        if not rows:
            log.info(f"  No more rows on page {page}")
            break

        for row in rows:
            try:
                name_tag  = row.select_one("td.td__name a.td__nameWrapper p")
                price_tag = row.select_one("td.td__price")
                mfr_tag   = row.select_one("td.td__name span.td__nameWrapper")

                if not name_tag:
                    continue

                name  = name_tag.get_text(strip=True)
                price = safe_price(price_tag.get_text(strip=True)) if price_tag else None

                # Manufacturer is usually the first word of the name
                manufacturer = name.split()[0] if name else None

                payload = build_payload(component_type, name, manufacturer, price, row, soup)
                if post_component(payload):
                    saved += 1

            except Exception as e:
                log.debug(f"  Row parse error: {e}")

        log.info(f"  Page {page} done. Total saved so far: {saved}")
        time.sleep(DELAY)

    return saved


def build_payload(component_type: str, name: str, manufacturer: str | None,
                  price: float | None, row, soup) -> dict:
    """Build the dict that matches ProductsBase."""
    now = datetime.now(timezone.utc).isoformat()

    payload: dict = {
        "name":         name,
        "type":         component_type,
        "manufacturer": manufacturer,
        "price":        price,
        "created_at":   now,
        "updated_at":   now,
    }

    # ── Type-specific field extraction ────────────────────────────────────────
    specs = {}

    if component_type == "CPU":
        _extract_cpu(row, payload, specs)
    elif component_type == "GPU":
        _extract_gpu(row, payload, specs)
    elif component_type == "Motherboard":
        _extract_motherboard(row, payload, specs)
    elif component_type == "RAM":
        _extract_ram(row, payload, specs)
    elif component_type == "Storage":
        _extract_storage(row, payload, specs)
    elif component_type == "PSU":
        _extract_psu(row, payload, specs)

    if specs:
        payload["specs"] = specs

    return payload


def _text(row, selector: str) -> str:
    tag = row.select_one(selector)
    return tag.get_text(strip=True) if tag else ""


def _extract_cpu(row, p: dict, specs: dict):
    tds = row.select("td.td__spec")
    if len(tds) >= 3:
        specs["cores"]        = _text(row, "td.td__spec:nth-child(3)")
        specs["base_clock"]   = _text(row, "td.td__spec:nth-child(4)")
        specs["boost_clock"]  = _text(row, "td.td__spec:nth-child(5)")
    tdp_text = _text(row, "td.td__spec:nth-child(6)")
    p["tdp"]    = safe_int(tdp_text) if tdp_text else None
    p["socket"] = _text(row, "td.td__spec:nth-child(2)") or None


def _extract_gpu(row, p: dict, specs: dict):
    specs["vram"]       = _text(row, "td.td__spec:nth-child(3)")
    specs["core_clock"] = _text(row, "td.td__spec:nth-child(4)")
    tdp_text = _text(row, "td.td__spec:nth-child(5)")
    p["tdp"]    = safe_int(tdp_text) if tdp_text else None
    p["wattage"] = p["tdp"]


def _extract_motherboard(row, p: dict, specs: dict):
    p["socket"]      = _text(row, "td.td__spec:nth-child(2)") or None
    p["chipset"]     = _text(row, "td.td__spec:nth-child(3)") or None
    p["form_factor"] = _text(row, "td.td__spec:nth-child(4)") or None
    ram_slots = _text(row, "td.td__spec:nth-child(5)")
    p["ram_slots"]   = safe_int(ram_slots) if ram_slots else None
    max_ram = _text(row, "td.td__spec:nth-child(6)")
    p["max_ram_capacity"] = safe_int(max_ram) if max_ram else None


def _extract_ram(row, p: dict, specs: dict):
    p["ram_type"]  = _text(row, "td.td__spec:nth-child(2)") or None
    p["ram_speed"] = _text(row, "td.td__spec:nth-child(3)") or None
    size_text = _text(row, "td.td__spec:nth-child(4)")
    specs["size"] = size_text


def _extract_storage(row, p: dict, specs: dict):
    p["storage_type"] = _text(row, "td.td__spec:nth-child(2)") or None
    cap_text = _text(row, "td.td__spec:nth-child(3)")
    p["storage_capacity"] = safe_int(cap_text) if cap_text else None


def _extract_psu(row, p: dict, specs: dict):
    watt_text = _text(row, "td.td__spec:nth-child(3)")
    p["wattage"] = safe_int(watt_text) if watt_text else None
    specs["efficiency"] = _text(row, "td.td__spec:nth-child(2)")


# ── Source 2 — TechPowerUp GPU Database (free JSON-like HTML) ─────────────────
# Supplement GPU data with richer specs from TechPowerUp

def scrape_techpowerup_gpus(max_items: int = 50):
    log.info("Scraping TechPowerUp GPU database (supplement)")
    url  = "https://www.techpowerup.com/gpu-specs/"
    saved = 0

    try:
        resp = SESSION.get(url, timeout=15)
        soup = BeautifulSoup(resp.text, "html.parser")
        rows = soup.select("table.processors tbody tr")[:max_items]

        for row in rows:
            try:
                cols  = row.select("td")
                if len(cols) < 5:
                    continue

                name  = cols[0].get_text(strip=True)
                mfr   = "NVIDIA" if "GeForce" in name or "RTX" in name or "GTX" in name else \
                        "AMD"    if "Radeon"  in name or "RX"  in name else name.split()[0]
                vram  = cols[3].get_text(strip=True)
                tdp   = safe_int(cols[4].get_text(strip=True))

                payload = {
                    "name":         name,
                    "type":         "GPU",
                    "manufacturer": mfr,
                    "tdp":          tdp,
                    "wattage":      tdp,
                    "specs":        {"vram": vram},
                    "created_at":   datetime.now(timezone.utc).isoformat(),
                    "updated_at":   datetime.now(timezone.utc).isoformat(),
                }
                if post_component(payload):
                    saved += 1

            except Exception as e:
                log.debug(f"  Row error: {e}")

        time.sleep(DELAY)

    except Exception as e:
        log.error(f"TechPowerUp scrape failed: {e}")

    return saved


# ── Source 3 — Open Hardware Monitor / static seed data ───────────────────────
# Reliable fallback: a curated list of popular components with known specs.
# Useful to guarantee your DB always has *something* even if scraping is blocked.

SEED_COMPONENTS = [
    # CPUs
    {"name":"AMD Ryzen 9 7950X",   "type":"CPU","manufacturer":"AMD",   "price":549.00,"tdp":170,"socket":"AM5","specs":{"cores":"16","threads":"32"}},
    {"name":"AMD Ryzen 7 7700X",   "type":"CPU","manufacturer":"AMD",   "price":299.00,"tdp":105,"socket":"AM5","specs":{"cores":"8","threads":"16"}},
    {"name":"AMD Ryzen 5 7600X",   "type":"CPU","manufacturer":"AMD",   "price":229.00,"tdp":105,"socket":"AM5","specs":{"cores":"6","threads":"12"}},
    {"name":"Intel Core i9-14900K","type":"CPU","manufacturer":"Intel", "price":549.00,"tdp":125,"socket":"LGA1700","specs":{"cores":"24","threads":"32"}},
    {"name":"Intel Core i7-14700K","type":"CPU","manufacturer":"Intel", "price":379.00,"tdp":125,"socket":"LGA1700","specs":{"cores":"20","threads":"28"}},
    {"name":"Intel Core i5-14600K","type":"CPU","manufacturer":"Intel", "price":279.00,"tdp":125,"socket":"LGA1700","specs":{"cores":"14","threads":"20"}},
    # GPUs
    {"name":"NVIDIA RTX 4090",     "type":"GPU","manufacturer":"NVIDIA","price":1599.00,"tdp":450,"wattage":450,"specs":{"vram":"24 GB"}},
    {"name":"NVIDIA RTX 4080 Super","type":"GPU","manufacturer":"NVIDIA","price":999.00,"tdp":320,"wattage":320,"specs":{"vram":"16 GB"}},
    {"name":"NVIDIA RTX 4070 Ti",  "type":"GPU","manufacturer":"NVIDIA","price":749.00,"tdp":285,"wattage":285,"specs":{"vram":"12 GB"}},
    {"name":"NVIDIA RTX 4070",     "type":"GPU","manufacturer":"NVIDIA","price":549.00,"tdp":200,"wattage":200,"specs":{"vram":"12 GB"}},
    {"name":"NVIDIA RTX 4060 Ti",  "type":"GPU","manufacturer":"NVIDIA","price":399.00,"tdp":165,"wattage":165,"specs":{"vram":"16 GB"}},
    {"name":"AMD Radeon RX 7900 XTX","type":"GPU","manufacturer":"AMD", "price":899.00,"tdp":355,"wattage":355,"specs":{"vram":"24 GB"}},
    {"name":"AMD Radeon RX 7800 XT","type":"GPU","manufacturer":"AMD",  "price":449.00,"tdp":263,"wattage":263,"specs":{"vram":"16 GB"}},
    {"name":"AMD Radeon RX 7600",  "type":"GPU","manufacturer":"AMD",   "price":269.00,"tdp":165,"wattage":165,"specs":{"vram":"8 GB"}},
    # Motherboards
    {"name":"ASUS ROG Strix X670E-E","type":"Motherboard","manufacturer":"ASUS","price":449.00,"socket":"AM5","chipset":"X670E","form_factor":"ATX","ram_slots":4,"max_ram_capacity":128},
    {"name":"MSI MAG B650 Tomahawk","type":"Motherboard","manufacturer":"MSI","price":199.00,"socket":"AM5","chipset":"B650","form_factor":"ATX","ram_slots":4,"max_ram_capacity":128},
    {"name":"Gigabyte Z790 AORUS Elite","type":"Motherboard","manufacturer":"Gigabyte","price":249.00,"socket":"LGA1700","chipset":"Z790","form_factor":"ATX","ram_slots":4,"max_ram_capacity":128},
    {"name":"ASUS PRIME B760M-A","type":"Motherboard","manufacturer":"ASUS","price":129.00,"socket":"LGA1700","chipset":"B760","form_factor":"Micro-ATX","ram_slots":4,"max_ram_capacity":128},
    # RAM
    {"name":"Corsair Vengeance 32GB DDR5-6000","type":"RAM","manufacturer":"Corsair","price":109.00,"ram_type":"DDR5","ram_speed":"6000 MHz","tdp":5},
    {"name":"G.Skill Trident Z5 32GB DDR5-6400","type":"RAM","manufacturer":"G.Skill","price":129.00,"ram_type":"DDR5","ram_speed":"6400 MHz","tdp":5},
    {"name":"Kingston Fury Beast 16GB DDR4-3200","type":"RAM","manufacturer":"Kingston","price":44.00,"ram_type":"DDR4","ram_speed":"3200 MHz","tdp":3},
    {"name":"Corsair Vengeance LPX 32GB DDR4-3600","type":"RAM","manufacturer":"Corsair","price":74.00,"ram_type":"DDR4","ram_speed":"3600 MHz","tdp":3},
    # Storage
    {"name":"Samsung 990 Pro 2TB NVMe","type":"Storage","manufacturer":"Samsung","price":149.00,"storage_type":"NVMe SSD","storage_capacity":2000,"tdp":7},
    {"name":"WD Black SN850X 1TB NVMe","type":"Storage","manufacturer":"WD","price":99.00,"storage_type":"NVMe SSD","storage_capacity":1000,"tdp":7},
    {"name":"Seagate Barracuda 4TB HDD","type":"Storage","manufacturer":"Seagate","price":79.00,"storage_type":"HDD","storage_capacity":4000,"tdp":6},
    {"name":"Crucial MX500 1TB SATA SSD","type":"Storage","manufacturer":"Crucial","price":69.00,"storage_type":"SATA SSD","storage_capacity":1000,"tdp":3},
    # PSUs
    {"name":"Corsair RM1000x 1000W","type":"PSU","manufacturer":"Corsair","price":189.00,"wattage":1000,"tdp":0,"specs":{"efficiency":"80+ Gold","modular":"Full"}},
    {"name":"EVGA SuperNOVA 850 G6","type":"PSU","manufacturer":"EVGA","price":149.00,"wattage":850,"tdp":0,"specs":{"efficiency":"80+ Gold","modular":"Full"}},
    {"name":"Seasonic Focus GX-750","type":"PSU","manufacturer":"Seasonic","price":129.00,"wattage":750,"tdp":0,"specs":{"efficiency":"80+ Gold","modular":"Full"}},
    {"name":"be quiet! Pure Power 12 650W","type":"PSU","manufacturer":"be quiet!","price":89.00,"wattage":650,"tdp":0,"specs":{"efficiency":"80+ Gold","modular":"Semi"}},
    # Coolers
    {"name":"Noctua NH-D15",       "type":"Cooler","manufacturer":"Noctua","price":99.00,"tdp":250,"wattage":5},
    {"name":"Corsair iCUE H150i Elite","type":"Cooler","manufacturer":"Corsair","price":159.00,"tdp":350,"wattage":18,"specs":{"type":"360mm AIO"}},
    {"name":"be quiet! Dark Rock Pro 4","type":"Cooler","manufacturer":"be quiet!","price":89.00,"tdp":250,"wattage":5},
    {"name":"DeepCool AK620",      "type":"Cooler","manufacturer":"DeepCool","price":49.00,"tdp":260,"wattage":5},
    # Cases
    {"name":"Fractal Design Torrent","type":"Case","manufacturer":"Fractal Design","price":189.00,"form_factor":"ATX","specs":{"color":"Black"}},
    {"name":"Lian Li PC-O11 Dynamic","type":"Case","manufacturer":"Lian Li","price":139.00,"form_factor":"ATX","specs":{"color":"Black"}},
    {"name":"NZXT H510",           "type":"Case","manufacturer":"NZXT","price":79.00,"form_factor":"ATX","specs":{"color":"Black/White"}},
    {"name":"Corsair 4000D Airflow","type":"Case","manufacturer":"Corsair","price":94.00,"form_factor":"ATX","specs":{"color":"Black"}},
]


def seed_components():
    log.info(f"Seeding {len(SEED_COMPONENTS)} curated components...")
    now = datetime.now(timezone.utc).isoformat()
    saved = 0
    for item in SEED_COMPONENTS:
        item.setdefault("created_at", now)
        item.setdefault("updated_at", now)
        if post_component(item):
            saved += 1
        time.sleep(0.1)   # tiny delay to avoid hammering localhost
    log.info(f"Seed done — {saved}/{len(SEED_COMPONENTS)} saved.")
    return saved


# ── Main scrape job ───────────────────────────────────────────────────────────

def run_scrape(skip_live: bool = False):
    log.info("=" * 60)
    log.info(f"PCForge Scraper starting — {datetime.now()}")
    log.info("=" * 60)

    # 1. Always seed curated data first (fast, reliable)
    seed_components()

    if skip_live:
        log.info("Skipping live scrape (--seed-only flag).")
        return

    # 2. Live scrape from PCPartPicker
    total = 0
    for ctype, url_tpl in PCPP_CATEGORIES.items():
        try:
            n = scrape_pcpartpicker_category(ctype, url_tpl)
            total += n
        except Exception as e:
            log.error(f"Category {ctype} failed: {e}")
        time.sleep(DELAY)

    # 3. Supplement GPUs from TechPowerUp
    total += scrape_techpowerup_gpus()

    log.info(f"\nDone! Total components saved/updated this run: {total}")


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="PCForge component scraper")
    parser.add_argument("--schedule",  action="store_true", help="Run every 24 h (daemon mode)")
    parser.add_argument("--seed-only", action="store_true", help="Only insert curated seed data, skip live scrape")
    parser.add_argument("--api",       default=API_BASE,    help=f"Backend base URL (default: {API_BASE})")
    args = parser.parse_args()

    API_BASE = args.api.rstrip("/")

    if args.schedule:
        log.info("Scheduler mode — running now, then every 24 hours.")
        run_scrape(skip_live=args.seed_only)
        schedule.every(24).hours.do(run_scrape, skip_live=args.seed_only)
        while True:
            schedule.run_pending()
            time.sleep(60)
    else:
        run_scrape(skip_live=args.seed_only)