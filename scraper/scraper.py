#!/usr/bin/env python3
"""
RC-Results Web Scraper
Scrapes race results from rc-results.com for a configured club venue.
Supports:
  --incremental : Only scrapes new meetings not yet in raw_data/ (default)
  --full        : Scrapes all historical meetings from page 1 to the end
  --meeting-id <id> : Scrapes a specific meeting ID
"""

import os
import sys
import json
import re
import time
import argparse
from datetime import datetime, date, timezone
from html import unescape
from typing import Dict, List, Optional, Any
import requests

BASE_URL = "https://www.rc-results.com"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
CONFIG_PATH = os.path.join(PROJECT_ROOT, "club_config.json")
RAW_DATA_DIR = os.path.join(PROJECT_ROOT, "raw_data")
INDEX_PATH = os.path.join(RAW_DATA_DIR, "meetings_index.json")

# User agent for courteous requests
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 RCStatsBot/1.0"
}

def load_config() -> Dict[str, Any]:
    if not os.path.exists(CONFIG_PATH):
        raise FileNotFoundError(f"Config file not found: {CONFIG_PATH}")
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

def load_meetings_index() -> Dict[str, Any]:
    if os.path.exists(INDEX_PATH):
        try:
            with open(INDEX_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"scraped_meetings": {}}
    return {"scraped_meetings": {}}

def save_meetings_index(index_data: Dict[str, Any]):
    os.makedirs(RAW_DATA_DIR, exist_ok=True)
    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        json.dump(index_data, f, indent=2)

def clean_html(text: str) -> str:
    cleaned = re.sub(r'<[^>]+>', '', text)
    return unescape(cleaned).strip()

def parse_time_str(time_str: str) -> Optional[float]:
    """Parse lap time string like '14.47' into float seconds."""
    try:
        val = float(time_str.strip())
        return val if val > 0 else None
    except (ValueError, TypeError):
        return None

def parse_result_str(result_str: str) -> Dict[str, Any]:
    """Parse race result like '19 / 305.07' into laps and total seconds."""
    parts = result_str.split("/")
    if len(parts) == 2:
        try:
            laps = int(parts[0].strip())
            sec = float(parts[1].strip())
            return {"laps": laps, "total_seconds": sec, "raw": result_str.strip()}
        except ValueError:
            pass
    return {"laps": 0, "total_seconds": 0.0, "raw": result_str.strip()}

def parse_meeting_date(date_str: str) -> Optional[date]:
    """Parse meeting date string like '04-Oct-2026' or '04/10/2026'."""
    if not date_str:
        return None
    for fmt in ("%d-%b-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_str.strip(), fmt).date()
        except ValueError:
            pass
    return None

def is_future_meeting(date_str: str) -> bool:
    """Check if meeting date is in the future compared to today (UTC)."""
    m_date = parse_meeting_date(date_str)
    if not m_date:
        return False
    today = datetime.now(timezone.utc).date()
    return m_date > today

class RCResultsScraper:
    def __init__(self, venue_id: int):
        self.venue_id = venue_id
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    def _parse_meetings_from_html(self, html: str) -> List[Dict[str, Any]]:
        """Extract meeting rows from a VenueMeetings or VenueYearMeetings HTML page."""
        # Matches: <a href="/Viewer/Main/MeetingSummary?meetingId=18948">01-Mar-2026</a>
        # and:     <a href="/Viewer/Main/MeetingSummary?meetingId=18948">25/26 Winter Series Round 5</a>
        pattern = r'href="\/Viewer\/Main\/MeetingSummary\?meetingId=(\d+)">([^<]+)<\/a><\/td>\s*<td><a[^>]+>([^<]+)<\/a>'
        matches = re.findall(pattern, html)

        meetings = []
        for mid, date, title in matches:
            meetings.append({
                "meetingId": int(mid),
                "date": date.strip(),
                "title": title.strip()
            })
        return meetings

    def _fetch_catalog_page(self, url: str, label: str) -> tuple:
        """Fetch a meeting catalog page and return (meetings, html)."""
        print(f"[Scraper] Fetching {label}...")
        resp = self.session.get(url, timeout=20)
        if resp.status_code != 200:
            print(f"[Scraper] HTTP error {resp.status_code} for {url}")
            return [], ""
        html = resp.text
        return self._parse_meetings_from_html(html), html

    def get_venue_meetings_page(self, page: int = 1) -> List[Dict[str, Any]]:
        """Fetch list of meetings from a given venue page."""
        url = f"{BASE_URL}/Viewer/Main/VenueMeetings?venueId={self.venue_id}&page={page}"
        meetings, _ = self._fetch_catalog_page(url, f"meeting catalog page {page}")
        return meetings

    def get_all_venue_meetings(self) -> List[Dict[str, Any]]:
        """Fetch all historical meetings across recent pages and Previous Years archives."""
        all_meetings = []
        seen_ids = set()
        archived_years = []

        # 1. Crawl recent meetings on VenueMeetings
        page = 1
        while True:
            url = f"{BASE_URL}/Viewer/Main/VenueMeetings?venueId={self.venue_id}&page={page}"
            meetings, html = self._fetch_catalog_page(url, f"meeting catalog page {page}")
            if page == 1 and html:
                years = re.findall(r'VenueYearMeetings\?venueId=\d+(?:&amp;|&)year=(\d{4})', html)
                for y in years:
                    if y not in archived_years:
                        archived_years.append(y)
            if not meetings:
                break
            for m in meetings:
                if m["meetingId"] not in seen_ids:
                    seen_ids.add(m["meetingId"])
                    all_meetings.append(m)
            if f"page={page + 1}" not in html:
                break
            page += 1
            time.sleep(0.2)

        # 2. Crawl archived Previous Years pages (VenueYearMeetings)
        for year in archived_years:
            page = 1
            while True:
                url = f"{BASE_URL}/Viewer/Main/VenueYearMeetings?venueId={self.venue_id}&year={year}&page={page}"
                meetings, html = self._fetch_catalog_page(url, f"archived {year} catalog page {page}")
                if not meetings:
                    break
                for m in meetings:
                    if m["meetingId"] not in seen_ids:
                        seen_ids.add(m["meetingId"])
                        all_meetings.append(m)
                if f"page={page + 1}" not in html:
                    break
                page += 1
                time.sleep(0.2)

        return all_meetings

    def scrape_meeting(self, meeting_id: int, date: str, title: str) -> Dict[str, Any]:
        """Scrapes full meeting details including qualifying, finals, and races."""
        summary_url = f"{BASE_URL}/Viewer/Main/MeetingSummary?meetingId={meeting_id}"
        print(f"[Scraper] Scraping meeting {meeting_id} ({date} - {title})...")
        resp = self.session.get(summary_url, timeout=20)
        if resp.status_code != 200:
            raise RuntimeError(f"Failed to fetch summary for meeting {meeting_id}: HTTP {resp.status_code}")
        
        html = resp.text
        
        # 1. Parse all listings
        listings = re.findall(r'href="\/Viewer\/Main\/Listing\?listingId=(\d+)">([^<]+)<\/a>', html)
        
        # Identify Qualifying listings
        qual_listings = [(lid, name.strip()) for lid, name in listings if "Qualifying" in name]
        latest_qual_id = qual_listings[-1][0] if qual_listings else None
        
        # Identify Finals listing
        finals_overall_listings = [(lid, name.strip()) for lid, name in listings if "Finals - Overall Results" in name]
        finals_listing_id = finals_overall_listings[0][0] if finals_overall_listings else None

        # Identify Championship listing
        champ_listings = [(lid, name.strip()) for lid, name in listings if "Championship" in name]
        champ_listing_id = champ_listings[0][0] if champ_listings else None

        # 2. Extract final races and qualifying races from MeetingSummary
        final_races = re.findall(r'href="\/Viewer\/Main\/RaceResult\?raceId=(\d+)">([^<]*Final[^<]*)<\/a>', html, re.IGNORECASE)
        qual_races = re.findall(r'href="\/Viewer\/Main\/RaceResult\?raceId=(\d+)">([^<]*Race \d+ - (?!.*Final)[^<]*)<\/a>', html, re.IGNORECASE)

        # 3. Parse Qualifying Standings
        qualifying_standings = []
        if latest_qual_id:
            qualifying_standings = self._parse_qualifying_listing(latest_qual_id)

        # 4. Parse Finals Results
        finals_results = []
        if finals_listing_id:
            finals_results = self._parse_finals_listing(finals_listing_id)
        elif final_races:
            # Fallback: scrape individual final race result pages
            finals_results = self._parse_individual_final_races(final_races)

        # 5. Parse Qualifying Race Results for complete lap times & best laps
        heat_results = self._parse_heat_races(qual_races)

        # 6. Parse Championship Standings (if present)
        championship_data = None
        if champ_listing_id:
            championship_data = self._parse_championship_listing(champ_listing_id)

        meeting_data = {
            "id": meeting_id,
            "date": date,
            "title": title,
            "venue_id": self.venue_id,
            "scraped_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "qualifying": qualifying_standings,
            "finals": finals_results,
            "heats": heat_results,
            "championship": championship_data,
            "stats": {
                "total_finals": len(finals_results),
                "total_heat_entries": len(heat_results)
            }
        }
        return meeting_data

    def _parse_finals_listing(self, listing_id: str) -> List[Dict[str, Any]]:
        """Parses consolidated Finals - Overall Results listing."""
        url = f"{BASE_URL}/Viewer/Main/Listing?listingId={listing_id}"
        resp = self.session.get(url, timeout=20)
        if resp.status_code != 200:
            return []
        
        html = resp.text
        sections = re.findall(r'<h3>([^<]+)</h3>\s*<h4></h4>\s*<div>\s*<table[^>]*>(.*?)</table>', html, re.DOTALL)
        
        finals = []
        for section_title, table_html in sections:
            # e.g. "Stadium Trucks - A Final" or "2WD - B Final"
            parts = section_title.strip().split(" - ")
            raw_class = parts[0].strip() if len(parts) > 1 else section_title.strip()
            class_name = unescape(raw_class).strip()
            final_name = unescape(parts[1].strip()) if len(parts) > 1 else "A Final"
            
            rows = re.findall(r'<tr>(.*?)</tr>', table_html, re.DOTALL)
            for r in rows:
                cols = re.findall(r'<td[^>]*>(?:<text[^>]*>)?(.*?)(?:</text>)?</td>', r, re.DOTALL)
                if len(cols) >= 7:
                    pos = clean_html(cols[0])
                    car = clean_html(cols[1])
                    name = clean_html(cols[2])
                    result_raw = clean_html(cols[3])
                    ave_raw = clean_html(cols[4])
                    best10_raw = clean_html(cols[5])
                    best_raw = clean_html(cols[6])
                    
                    if not name or name == "Name":
                        continue
                    
                    res_parsed = parse_result_str(result_raw)
                    finals.append({
                        "class": class_name,
                        "final": final_name,
                        "position": int(pos) if pos.isdigit() else pos,
                        "car": int(car) if car.isdigit() else car,
                        "driver": name,
                        "laps": res_parsed["laps"],
                        "total_seconds": res_parsed["total_seconds"],
                        "result_str": result_raw,
                        "average_lap": parse_time_str(ave_raw),
                        "best10": parse_time_str(best10_raw),
                        "best_lap": parse_time_str(best_raw)
                    })
        return finals

    def _parse_individual_final_races(self, final_races: List[tuple]) -> List[Dict[str, Any]]:
        """Parses individual final race pages when consolidated listing is not present."""
        finals = []
        for race_id, race_title in final_races:
            time.sleep(0.05)
            url = f"{BASE_URL}/Viewer/Main/RaceResult?raceId={race_id}"
            resp = self.session.get(url, timeout=15)
            if resp.status_code != 200:
                continue
            
            # e.g. "Race 7 - 2wd - A Final"
            parts = race_title.split(" - ")
            class_name = unescape(parts[1].strip()) if len(parts) >= 2 else "Open"
            final_name = unescape(parts[2].strip()) if len(parts) >= 3 else "A Final"
            
            html = resp.text
            rows = re.findall(r'<tr>(.*?)</tr>', html, re.DOTALL)
            for r in rows:
                cols = re.findall(r'<td[^>]*>(.*?)</td>', r, re.DOTALL)
                cols_clean = [clean_html(c) for c in cols]
                if len(cols_clean) >= 6:
                    pos = cols_clean[0]
                    car = cols_clean[1]
                    name = cols_clean[2]
                    result_raw = cols_clean[3]
                    best10_raw = cols_clean[4]
                    best_raw = cols_clean[5]
                    
                    if not name or name == "Driver":
                        continue
                    
                    res_parsed = parse_result_str(result_raw)
                    finals.append({
                        "class": class_name,
                        "final": final_name,
                        "position": int(pos) if pos.isdigit() else pos,
                        "car": int(car) if car.isdigit() else car,
                        "driver": name,
                        "laps": res_parsed["laps"],
                        "total_seconds": res_parsed["total_seconds"],
                        "result_str": result_raw,
                        "average_lap": round(res_parsed["total_seconds"] / res_parsed["laps"], 2) if res_parsed["laps"] > 0 else None,
                        "best10": parse_time_str(best10_raw),
                        "best_lap": parse_time_str(best_raw)
                    })
        return finals

    def _parse_qualifying_listing(self, listing_id: str) -> List[Dict[str, Any]]:
        """Parses the overall qualifying standings table."""
        url = f"{BASE_URL}/Viewer/Main/Listing?listingId={listing_id}"
        resp = self.session.get(url, timeout=20)
        if resp.status_code != 200:
            return []
        
        html = resp.text
        sections = re.findall(r'<h3>([^<]+)</h3>\s*<h4></h4>\s*<div>\s*<table[^>]*>(.*?)</table>', html, re.DOTALL)
        
        quals = []
        for section_title, table_html in sections:
            class_name = unescape(section_title.strip())

            rows = re.findall(r'<tr>(.*?)</tr>', table_html, re.DOTALL)
            for r in rows:
                cols = re.findall(r'<td[^>]*>(?:<text[^>]*>)?(.*?)(?:</text>)?</td>', r, re.DOTALL)
                if len(cols) >= 3:
                    pos = clean_html(cols[0])
                    name = clean_html(cols[1])
                    best_run = clean_html(cols[2])
                    
                    if not name or name == "Name":
                        continue
                    
                    res_parsed = parse_result_str(best_run)
                    quals.append({
                        "class": class_name,
                        "position": int(pos) if pos.isdigit() else pos,
                        "driver": name,
                        "best_run": best_run,
                        "best_laps": res_parsed["laps"],
                        "best_seconds": res_parsed["total_seconds"]
                    })
        return quals

    def _parse_heat_races(self, qual_races: List[tuple]) -> List[Dict[str, Any]]:
        """Parses individual qualifying heat race pages for full lap times & best laps."""
        heats = []
        for race_id, race_title in qual_races:
            time.sleep(0.04)
            url = f"{BASE_URL}/Viewer/Main/RaceResult?raceId={race_id}"
            resp = self.session.get(url, timeout=15)
            if resp.status_code != 200:
                continue
            
            # e.g. "Race 6 - 2WD"
            parts = race_title.split(" - ")
            class_name = unescape(parts[1].strip()) if len(parts) >= 2 else "Open"

            html = resp.text
            rows = re.findall(r'<tr>(.*?)</tr>', html, re.DOTALL)
            for r in rows:
                cols = re.findall(r'<td[^>]*>(.*?)</td>', r, re.DOTALL)
                cols_clean = [clean_html(c) for c in cols]
                if len(cols_clean) >= 6:
                    pos = cols_clean[0]
                    name = cols_clean[2]
                    result_raw = cols_clean[3]
                    best10_raw = cols_clean[4]
                    best_raw = cols_clean[5]
                    
                    if not name or name == "Driver":
                        continue
                    
                    res_parsed = parse_result_str(result_raw)
                    heats.append({
                        "class": class_name,
                        "driver": name,
                        "heat_title": race_title,
                        "laps": res_parsed["laps"],
                        "total_seconds": res_parsed["total_seconds"],
                        "best10": parse_time_str(best10_raw),
                        "best_lap": parse_time_str(best_raw)
                    })
        return heats

    def _parse_championship_listing(self, listing_id: str) -> Optional[Dict[str, Any]]:
        """Parses consolidated Championship listing table."""
        url = f"{BASE_URL}/Viewer/Main/Listing?listingId={listing_id}"
        resp = self.session.get(url, timeout=20)
        if resp.status_code != 200:
            return None
        return self._parse_championship_html(resp.text, listing_id)

    def _parse_championship_html(self, html: str, listing_id: Optional[str] = None) -> Dict[str, Any]:
        """Parses Championship standings page with series title, drop rule, classes, and round scores."""
        series_title = ""
        rule_text = ""
        
        m_series = re.search(r'<h2>Championship</h2>\s*<h3>(.*?)</h3>(?:\s*<h4>(.*?)</h4>)?', html, re.I)
        if m_series:
            series_title = clean_html(m_series.group(1))
            if m_series.group(2):
                rule_text = clean_html(m_series.group(2))
                
        tables = re.findall(r'<table[^>]*>([\s\S]*?)</table>', html, re.I)
        table_pos = [m.start() for m in re.finditer(r'<table', html, re.I)]
        
        classes_data = {}
        for idx, p in enumerate(table_pos):
            header_area = html[max(0, p - 300):p]
            h3_matches = list(re.finditer(r'<h3[^>]*>(.*?)</h3>', header_area, re.I))
            if not h3_matches:
                continue
            raw_cname = clean_html(h3_matches[-1].group(1))
            if not raw_cname or raw_cname.lower() == "championship" or raw_cname == series_title:
                continue
                
            t_html = tables[idx]
            rows = re.findall(r'<tr[^>]*>([\s\S]*?)</tr>', t_html, re.I)
            if not rows:
                continue
                
            th_cells = re.findall(r'<t[hd][^>]*>([\s\S]*?)</t[hd]>', rows[0], re.I)
            headers = [clean_html(c) for c in th_cells]
            
            driver_standings = []
            for r in rows[1:]:
                td_cells = re.findall(r'<t[hd][^>]*>([\s\S]*?)</t[hd]>', r, re.I)
                if len(td_cells) < 4:
                    continue
                    
                pos_val = clean_html(td_cells[0])
                driver_val = clean_html(td_cells[1])
                ability_val = clean_html(td_cells[2])
                pts_val = clean_html(td_cells[3])
                
                if not driver_val or driver_val.lower() in ("name", "driver"):
                    continue
                
                rounds_list = []
                for c_idx in range(4, len(td_cells)):
                    cell_html = td_cells[c_idx]
                    score_str = clean_html(cell_html)
                    is_drop = "darkgray" in cell_html.lower()
                    r_name = headers[c_idx] if c_idx < len(headers) else f"R{c_idx - 3}"
                    
                    score_num = int(score_str) if score_str.isdigit() else score_str
                    rounds_list.append({
                        "round": r_name,
                        "points": score_num,
                        "dropped": is_drop
                    })
                    
                driver_standings.append({
                    "pos": int(pos_val) if pos_val.isdigit() else pos_val,
                    "driver": driver_val,
                    "ability": ability_val,
                    "total_points": int(pts_val) if pts_val.isdigit() else pts_val,
                    "rounds": rounds_list
                })
                
            classes_data[raw_cname] = {
                "class_name": raw_cname,
                "round_names": headers[4:] if len(headers) > 4 else [],
                "standings": driver_standings
            }
            
        return {
            "listing_id": int(listing_id) if listing_id and str(listing_id).isdigit() else listing_id,
            "title": series_title,
            "rule": rule_text,
            "classes": classes_data
        }

    def backfill_championships(self, force: bool = False):
        """Backfill championship data into existing raw_data/meeting_*.json files."""
        if not os.path.exists(RAW_DATA_DIR):
            print("[Scraper] No raw_data directory found.")
            return

        files = [f for f in os.listdir(RAW_DATA_DIR) if f.startswith("meeting_") and f.endswith(".json")]
        print(f"[Scraper] Checking {len(files)} raw meeting files for championship data...")

        updated_count = 0
        for f in sorted(files):
            file_path = os.path.join(RAW_DATA_DIR, f)
            try:
                with open(file_path, "r", encoding="utf-8") as jf:
                    mdata = json.load(jf)
            except Exception as e:
                print(f"[Scraper] Failed to read {f}: {e}")
                continue

            if not force and "championship" in mdata and mdata["championship"] is not None:
                continue

            mid = mdata.get("id")
            if not mid:
                continue

            print(f"[Scraper] Fetching championship for meeting {mid} ({mdata.get('title')})...")
            summary_url = f"{BASE_URL}/Viewer/Main/MeetingSummary?meetingId={mid}"
            resp = self.session.get(summary_url, timeout=20)
            if resp.status_code != 200:
                print(f"[Scraper] Warning: HTTP {resp.status_code} for meeting {mid}")
                continue

            listings = re.findall(r'href="\/Viewer\/Main\/Listing\?listingId=(\d+)">([^<]+)<\/a>', resp.text)
            champ_listings = [(lid, name.strip()) for lid, name in listings if "Championship" in name]

            champ_data = None
            if champ_listings:
                lid = champ_listings[0][0]
                champ_data = self._parse_championship_listing(lid)

            mdata["championship"] = champ_data
            with open(file_path, "w", encoding="utf-8") as jf:
                json.dump(mdata, jf, indent=2)

            updated_count += 1
            time.sleep(0.3)

        print(f"[Scraper] Championship backfill complete! Updated {updated_count} meeting file(s).")


def clean_raw_data():
    """Remove all meeting_*.json files from raw_data directory."""
    if os.path.exists(RAW_DATA_DIR):
        count = 0
        for f in os.listdir(RAW_DATA_DIR):
            if f.startswith("meeting_") and f.endswith(".json"):
                try:
                    os.remove(os.path.join(RAW_DATA_DIR, f))
                    count += 1
                except OSError as e:
                    print(f"[Scraper] Warning: could not delete {f}: {e}")
        if count > 0:
            print(f"[Scraper] Purged {count} old raw meeting file(s) from {RAW_DATA_DIR}")


def run_scraper(mode: str = "incremental", specific_id: Optional[int] = None, clean: bool = False):
    config = load_config()
    venue_id = config.get("venueId", 1119)
    scraper = RCResultsScraper(venue_id)
    
    os.makedirs(RAW_DATA_DIR, exist_ok=True)
    index = load_meetings_index()
    scraped_map = index.get("scraped_meetings", {})
    last_venue_id = index.get("venue_id")

    # If index does not explicitly record venue_id yet, infer from existing meeting files
    if last_venue_id is None and os.path.exists(RAW_DATA_DIR):
        for f in os.listdir(RAW_DATA_DIR):
            if f.startswith("meeting_") and f.endswith(".json"):
                try:
                    with open(os.path.join(RAW_DATA_DIR, f), "r", encoding="utf-8") as mf:
                        mdata = json.load(mf)
                        if "venue_id" in mdata:
                            last_venue_id = mdata["venue_id"]
                            break
                except Exception:
                    pass

    venue_changed = (last_venue_id is not None and last_venue_id != venue_id)
    if clean or venue_changed:
        if venue_changed:
            print(f"[Scraper] Detected venue change from {last_venue_id} to {venue_id}!")
            print(f"[Scraper] Automatically cleaning previous club data to prevent cross-contamination...")
        elif clean:
            print(f"[Scraper] Clean requested. Purging raw data for venue {venue_id}...")
        
        clean_raw_data()
        scraped_map = {}
        index = {"venue_id": venue_id, "scraped_meetings": {}}
        save_meetings_index(index)
    else:
        if index.get("venue_id") != venue_id:
            index["venue_id"] = venue_id
            save_meetings_index(index)

    if specific_id:
        meetings_to_scrape = [{"meetingId": specific_id, "date": "Manual", "title": f"Meeting {specific_id}"}]
    elif mode == "full":
        print(f"[Scraper] Mode: FULL BACKFILL for venueId {venue_id}...")
        all_meetings = scraper.get_all_venue_meetings()
        # Filter out upcoming future meetings during full scrape
        meetings_to_scrape = [m for m in all_meetings if not is_future_meeting(m.get("date", ""))]
    else:
        print(f"[Scraper] Mode: INCREMENTAL CHECK for venueId {venue_id}...")
        # Check first page
        page1 = scraper.get_venue_meetings_page(1)
        new_meetings = []
        for m in page1:
            mid_str = str(m["meetingId"])
            m_date = m.get("date", "")

            # 1. Skip future / upcoming meetings that have not occurred yet
            if is_future_meeting(m_date):
                print(f"[Scraper] Meeting {m['meetingId']} ({m_date} - {m['title']}) is an upcoming event. Skipping until race day.")
                continue

            # 2. Check if meeting needs to be scraped:
            # - Not yet in index, OR
            # - In index, but was marked not complete (is_complete == False)
            if mid_str not in scraped_map:
                new_meetings.append(m)
            elif not scraped_map[mid_str].get("is_complete", True):
                print(f"[Scraper] Meeting {m['meetingId']} ({m['title']}) was previously incomplete (no finals). Re-checking...")
                new_meetings.append(m)

        if not new_meetings:
            print("[Scraper] All completed meetings on page 1 are already scraped. Everything is up to date!")
            return
        print(f"[Scraper] Found {len(new_meetings)} new or incomplete meeting(s) to process!")
        meetings_to_scrape = new_meetings

    print(f"[Scraper] Total meetings to process: {len(meetings_to_scrape)}")
    for m in meetings_to_scrape:
        mid = m["meetingId"]
        date = m["date"]
        title = m["title"]
        file_path = os.path.join(RAW_DATA_DIR, f"meeting_{mid}.json")
        
        try:
            meeting_data = scraper.scrape_meeting(mid, date, title)
            
            # A meeting is complete if finals have been run
            has_finals = len(meeting_data.get("finals", [])) > 0
            is_complete = has_finals

            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(meeting_data, f, indent=2)
            
            scraped_map[str(mid)] = {
                "date": date,
                "title": title,
                "scraped_at": meeting_data["scraped_at"],
                "is_complete": is_complete
            }
            index["venue_id"] = venue_id
            index["scraped_meetings"] = scraped_map
            save_meetings_index(index)
            
            status_tag = "COMPLETE" if is_complete else "IN PROGRESS (no finals yet)"
            print(f"[Scraper] Successfully saved {file_path} [{status_tag}]")
        except Exception as e:
            print(f"[Scraper] Error scraping meeting {mid}: {e}")
        
        time.sleep(0.5)

    print("[Scraper] Scraping complete!")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="RC-Results Scraper")
    parser.add_argument("--full", action="store_true", help="Scrape all historical meetings")
    parser.add_argument("--incremental", action="store_true", help="Only scrape new meetings (default)")
    parser.add_argument("--clean", action="store_true", help="Clean raw_data and index before scraping")
    parser.add_argument("--meeting-id", type=int, help="Scrape a single specific meeting ID")
    parser.add_argument("--backfill-championships", action="store_true", help="Backfill championship data into existing meeting files")
    args = parser.parse_args()

    if args.backfill_championships:
        config = load_config()
        scraper = RCResultsScraper(config.get("venueId", 1119))
        scraper.backfill_championships()
        sys.exit(0)

    mode = "full" if args.full else "incremental"
    run_scraper(mode=mode, specific_id=args.meeting_id, clean=args.clean)
