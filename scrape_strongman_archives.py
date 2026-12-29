#!/usr/bin/env python3
"""
StrongmanArchives.com Full Contest Results Scraper
-------------------------------------------------
Features:
1. Incrementally scrapes contest pages from ID 1 onwards.
2. Extracts contest metadata, competitor names, rankings, countries, and total scores.
3. Excludes individual event breakdowns as requested.
4. Auto-resume: Reads existing JSON output and picks up from where it left off.
5. End detection: Stop condition triggers after N consecutive invalid/empty pages.
"""

import os
import sys
import time
import json
import logging
import requests
from bs4 import BeautifulSoup

# Ensure UTF-8 output formatting for terminal logs
if sys.stdout.encoding != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

# Configure Logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)

JSON_FILE = "strongman_contests_dataset.json"
BASE_URL = "https://strongmanarchives.com/viewContest.php?id="
AJAX_URL = "https://strongmanarchives.com/fetchContestResult.php"
MAX_CONSECUTIVE_EMPTY = 15  # Stop scraping after 15 consecutive empty IDs (approx 2-3 sec check)
REQUEST_DELAY_SEC = 0.15    # Fast politeness delay between requests

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

def is_excluded_contest(contest_name):
    name = (contest_name or "").lower()
    # Exclude single-lift World Deadlift and World Log Lift Championships
    if (
        "world deadlift" in name or "deadlift championship" in name or "deadlift championchip" in name or
        "world log lift" in name or "log lift championship" in name or "log lift championchip" in name or
        "log lift world championship" in name
    ):
        return True
    # Exclude OSG Women's Qualifiers (same event/weekend as World's Strongest Woman; only WSW should count)
    if (
        ("osg" in name or "official strongman" in name)
        and ("women" in name or "woman" in name)
        and ("qualifier" in name or "qualifying" in name)
    ):
        return True
    return False

def load_existing_data(file_path):
    """
    Loads existing scraped dataset if present and filters out excluded contests.
    Returns:
      data (list of dict): All previously scraped contest objects.
      scraped_ids (set): Set of contest IDs already processed.
    """
    if os.path.exists(file_path):
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                raw_data = json.load(f)
                data = [item for item in raw_data if not is_excluded_contest(item.get('contest_name', ''))]
                scraped_ids = {item['contest_id'] for item in raw_data if 'contest_id' in item}
                logging.info(f"Loaded existing data from {file_path}. Found {len(data)} valid contests ({len(scraped_ids)} unique IDs).")
                return data, scraped_ids
        except Exception as e:
            logging.error(f"Error reading existing {file_path}: {e}. Starting fresh.")
    return [], set()

def save_data(data, file_path):
    """
    Safely saves data to JSON file with retry handling for Windows file locking.
    """
    temp_file = f"{file_path}.tmp"
    try:
        with open(temp_file, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        
        for attempt in range(5):
            try:
                os.replace(temp_file, file_path)
                return
            except PermissionError:
                time.sleep(0.3 * (attempt + 1))
        
        # Fallback direct write if atomic replace is locked
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logging.warning(f"Warning writing save file: {e}")

def scrape_contest(session, contest_id):
    """
    Scrapes a single contest by ID.
    Returns contest dict if valid and non-empty, otherwise None.
    """
    contest_url = f"{BASE_URL}{contest_id}"
    r_page = None
    for attempt in range(4):
        try:
            r_page = session.get(contest_url, timeout=12)
            if r_page.status_code == 200:
                break
            elif r_page.status_code in [429, 500, 502, 503, 504]:
                time.sleep(0.5 * (attempt + 1))
            else:
                break
        except Exception as e:
            if attempt == 3:
                logging.warning(f"[ID {contest_id}] Network error fetching page: {e}")
                return None
            time.sleep(0.5 * (attempt + 1))

    if not r_page or r_page.status_code != 200:
        return None

    # Strongman Archives redirects valid contests to /contests/{id}/{slug} or keeps viewContest.php
    if "viewContest.php" not in r_page.url and "/contests/" not in r_page.url:
        return None

    soup = BeautifulSoup(r_page.content, 'html.parser')

    # Extract Contest Title & Details with robust 3-tier strategy
    h3 = soup.find('h3')
    contest_name = h3.text.strip() if (h3 and h3.text.strip() and h3.text.strip() != '#') else None

    if not contest_name and soup.title and soup.title.string:
        t = soup.title.string.strip()
        t_clean = t.replace("Strongman Archives - ", "").strip()
        if t_clean:
            contest_name = t_clean

    details_line = ""
    table0 = soup.find('table')
    if table0:
        tr0 = table0.find('tr')
        if tr0 and tr0.text.strip() and not tr0.text.strip().startswith('#'):
            lines = [l.strip() for l in tr0.text.strip().split('\n') if l.strip()]
            if lines and (not contest_name or contest_name == '#'):
                contest_name = lines[0]
            if len(lines) > 1:
                details_line = lines[1]

    if not contest_name or contest_name == '#':
        return None

    if is_excluded_contest(contest_name):
        logging.info(f"[ID {contest_id}] Excluded single-lift contest: {contest_name}")
        return None

    # Fetch competitor results via AJAX endpoint
    post_headers = {
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
        'X-Requested-With': 'XMLHttpRequest',
        'Referer': r_page.url or contest_url
    }
    
    r_ajax = None
    for attempt in range(4):
        try:
            r_ajax = session.post(
                AJAX_URL,
                data=f"contestID={contest_id}&unitDisplay=metric",
                headers=post_headers,
                timeout=12
            )
            if r_ajax.status_code == 200:
                break
            elif r_ajax.status_code in [429, 500, 502, 503, 504]:
                time.sleep(0.5 * (attempt + 1))
            else:
                break
        except Exception as e:
            if attempt == 3:
                logging.warning(f"[ID {contest_id}] Error fetching AJAX results: {e}")
                return None
            time.sleep(0.5 * (attempt + 1))

    if not r_ajax or r_ajax.status_code != 200:
        return None

    competitors = []
    try:
        data_json = r_ajax.json()
        raw_rows = data_json.get('data', [])
        
        for row in raw_rows:
            if len(row) >= 4:
                rank_str = str(row[0]).strip()
                
                # Extract Full Competitor Name from title="Full Name" in HTML link
                comp_soup = BeautifulSoup(row[1], 'html.parser')
                a_comp = comp_soup.find('a')
                person_name = a_comp.get('title', '').strip() if a_comp else comp_soup.text.strip()
                
                # Extract Country
                country_soup = BeautifulSoup(row[2], 'html.parser')
                a_country = country_soup.find('a')
                country = a_country.get('title', '').strip() if a_country else country_soup.text.strip()
                
                # Extract Total Score
                raw_score = row[3]
                try:
                    score = float(raw_score) if raw_score is not None else None
                except (ValueError, TypeError):
                    score = str(raw_score).strip()

                competitors.append({
                    "rank": rank_str,
                    "person_name": person_name,
                    "country": country,
                    "score": score
                })
    except Exception as e:
        logging.warning(f"[ID {contest_id}] JSON parsing error: {e}")
        return None

    if not competitors:
        return None

    return {
        "contest_id": contest_id,
        "contest_name": contest_name,
        "details": details_line,
        "url": r_page.url or contest_url,
        "total_competitors": len(competitors),
        "results": competitors
    }

def is_pending_contest(contest_obj):
    """
    Returns True if a contest has pending / placeholder results (e.g. rank '-' or no numeric ranks).
    """
    if not contest_obj:
        return True
    results = contest_obj.get('results', [])
    if not results:
        return True
    
    # If all results have '-' or non-digit ranks, it's an uncompleted/upcoming placeholder contest
    has_numeric_rank = any(str(r.get('rank', '')).strip().isdigit() for r in results)
    return not has_numeric_rank

def main():
    logging.info("Starting Strongman Archives Contest Scraper...")
    existing_data, scraped_ids = load_existing_data(JSON_FILE)
    
    # Map data by contest_id for easy updates
    dataset_map = {item['contest_id']: item for item in existing_data}

    session = requests.Session()
    session.headers.update(headers)

    # Specific contest IDs passed via CLI arguments
    cli_ids = [int(arg) for arg in sys.argv[1:] if arg.isdigit()]
    if cli_ids:
        logging.info(f"Targeting {len(cli_ids)} specific contest ID(s) from CLI: {cli_ids}")
        for cid in cli_ids:
            cdata = scrape_contest(session, cid)
            if cdata:
                dataset_map[cid] = cdata
                logging.info(f"★ [ID {cid}] Ingested: '{cdata['contest_name']}' ({cdata['total_competitors']} competitors)")
            else:
                logging.warning(f"✗ [ID {cid}] Failed to fetch or invalid contest.")
            time.sleep(REQUEST_DELAY_SEC)
        save_data(list(dataset_map.values()), JSON_FILE)
        logging.info("CLI targeted scraping complete.")
        return

    # -------------------------------------------------------------
    # PHASE 1: Re-scrape all pending / upcoming competitions
    # -------------------------------------------------------------
    pending_ids = [cid for cid, c in dataset_map.items() if is_pending_contest(c)]
    logging.info(f"Found {len(pending_ids)} pending/upcoming contests in database to check for updates: {pending_ids}")

    updated_pending_count = 0
    for cid in pending_ids:
        logging.info(f"Checking pending contest ID {cid} for finalized results...")
        contest_data = scrape_contest(session, cid)
        if contest_data:
            if not is_pending_contest(contest_data):
                dataset_map[cid] = contest_data
                updated_pending_count += 1
                logging.info(f"★ [ID {cid}] FINALIZED RESULTS INGESTED: '{contest_data['contest_name']}' ({contest_data['total_competitors']} competitors)")
            else:
                # Update details/roster if changed
                dataset_map[cid] = contest_data
                logging.info(f"• [ID {cid}] '{contest_data['contest_name']}' still pending / in progress.")
        time.sleep(REQUEST_DELAY_SEC)

    if updated_pending_count > 0:
        logging.info(f"Saved {updated_pending_count} newly finalized competitions to '{JSON_FILE}'.")
        save_data(list(dataset_map.values()), JSON_FILE)

    # -------------------------------------------------------------
    # PHASE 2: Discover and scrape new contest IDs
    # -------------------------------------------------------------
    if scraped_ids:
        start_id = max(scraped_ids) + 1
        logging.info(f"Checking for new contest IDs starting from {start_id} (max existing ID: {max(scraped_ids)})...")
    else:
        start_id = 1
        logging.info("Starting fresh from Contest ID 1")

    current_id = start_id
    consecutive_empty = 0
    scraped_count_session = 0

    try:
        while True:
            # Skip if ID was already scraped
            if current_id in dataset_map:
                current_id += 1
                continue

            contest_data = scrape_contest(session, current_id)

            if contest_data:
                dataset_map[current_id] = contest_data
                scraped_ids.add(current_id)
                scraped_count_session += 1
                consecutive_empty = 0  # Reset consecutive empty counter

                logging.info(
                    f"✓ [ID {current_id}] {contest_data['contest_name']} "
                    f"({contest_data['total_competitors']} competitors)"
                )

                # Save to disk
                save_data(list(dataset_map.values()), JSON_FILE)
            else:
                consecutive_empty += 1
                logging.info(f"✗ [ID {current_id}] Empty / No Contest Data ({consecutive_empty}/{MAX_CONSECUTIVE_EMPTY})")

                # Check End of List Condition
                if consecutive_empty >= MAX_CONSECUTIVE_EMPTY:
                    logging.info(
                        f"\nReached end of possible results! Encountered {MAX_CONSECUTIVE_EMPTY} "
                        f"consecutive empty pages at ID {current_id}."
                    )
                    break

            current_id += 1
            time.sleep(REQUEST_DELAY_SEC)

    except KeyboardInterrupt:
        logging.info("\nScraping interrupted by user (Ctrl+C). Progress saved safely.")
    finally:
        final_list = list(dataset_map.values())
        save_data(final_list, JSON_FILE)
        logging.info(f"Done! {updated_pending_count} pending shows updated with final results, {scraped_count_session} new contest IDs added.")
        logging.info(f"Total dataset size: {len(final_list)} contests saved in '{JSON_FILE}'.")

if __name__ == "__main__":
    main()
