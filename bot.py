import os
import json
import time
import datetime
import requests
from google import genai

# 1. YOUR 22 STOCK TICKERS
TICKERS = [
    "BYND", "HIMS", "AMD", "ELF", "SOFI", "HNST", "TSLA", "PLTR", 
    "FUBO", "CRM", "NOW", "META", "PATH", "WYNN", "BABA", "COIN", 
    "GOOG", "CELH", "CAKE", "SPCX", "NKE", "NFLX"
]

# SEC EDGAR requires a contact email in the header (free, no signup needed)
SEC_HEADERS = {"User-Agent": "PersonalEarningsBot research@example.com"}

current_year = datetime.date.today().year
YEARS_TO_CHECK = [str(current_year), str(current_year + 1)]
QUARTERS = ["1", "2", "3", "4"]

av_key = os.environ["AV_KEY"]
gemini_key = os.environ["GEMINI_KEY"]
discord_url = os.environ["DISCORD_URL"]

client = genai.Client(api_key=gemini_key)

MEMORY_FILE = "memory.json"
if os.path.exists(MEMORY_FILE):
    with open(MEMORY_FILE, "r") as f:
        memory = json.load(f)
else:
    memory = {"read_calls": [], "market_caps": {}, "sec_reports": []}

if "sec_reports" not in memory:
    memory["sec_reports"] = []

checks_today = 0
MAX_DAILY_CHECKS = 24
BASE_URL = "https://www." + "alphavantage.co" + "/query"

def send_to_discord(text):
    chunks = [text[i:i+1900] for i in range(0, len(text), 1900)]
    for chunk in chunks:
        requests.post(discord_url, json={"content": chunk})
        time.sleep(0.5)

def ask_gemini(prompt_text):
    for attempt in range(3):
        try:
            res = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt_text,
            )
            return res.text
        except Exception as e:
            print(f"Server busy (attempt {attempt + 1}/3), waiting 15s...")
            time.sleep(15)
    return None

# --- PART A: FETCH SEC EDGAR TICKER MAP (100% FREE, NO LIMITS) ---
def get_sec_cik_map():
    try:
r = requests.get("https://www." + "sec.gov/files/company_tickers.json", headers=SEC_HEADERS)

        data = r.json()
        return {item["ticker"].upper(): str(item["cik_str"]).zfill(10) for item in data.values()}
    except Exception as e:
        print("Could not load SEC ticker map:", e)
        return {}

def get_latest_sec_financials(cik):
    try:
url = "https://data." + "sec.gov/api/xbrl/companyfacts/CIK" + f"{cik}.json"

        facts = requests.get(url, headers=SEC_HEADERS).json().get("facts", {}).get("us-gaap", {})
        time.sleep(0.2) # Respect SEC 10 requests/sec limit

        def extract_recent_two(tag_list):
            for tag in tag_list:
                if tag in facts:
                    units = facts[tag].get("units", {}).get("USD", [])
                    # Filter for quarterly/annual 10-Q and 10-K filings
                    filings = [u for u in units if u.get("form") in ["10-Q", "10-K"] and "val" in u]
                    # Deduplicate by end date, keeping newest filed
                    by_end = {}
                    for f in filings:
                        end = f["end"]
                        if end not in by_end or f["filed"] > by_end[end]["filed"]:
                            by_end[end] = f
                    sorted_vals = sorted(by_end.values(), key=lambda x: x["end"], reverse=True)
                    if len(sorted_vals) >= 2:
                        curr, prev = sorted_vals[0], sorted_vals[1]
                        direction = "UP" if curr["val"] > prev["val"] else "DOWN"
                        curr_m = round(curr["val"] / 1_000_000, 1)
                        prev_m = round(prev["val"] / 1_000_000, 1)
                        return f"${curr_m}M ({direction} from ${prev_m}M prior period, ended {curr['end']})", curr["filed"]
            return "Not reported in US-GAAP XBRL", None

        cash_str, filed_date = extract_recent_two(["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"])
        debt_str, _ = extract_recent_two(["LongTermDebtAndCapitalLeaseObligations", "LongTermDebt", "DebtCurrent"])
        ni_str, _ = extract_recent_two(["NetIncomeLoss"])
        ocf_str, _ = extract_recent_two(["NetCashProvidedByUsedInOperatingActivities"])
        capex_str, _ = extract_recent_two(["PaymentsToAcquirePropertyPlantAndEquipment"])

        return {
            "filed": filed_date,
            "cash": cash_str,
            "debt": debt_str,
            "net_income": ni_str,
            "operating_cash_flow": ocf_str,
            "capex": capex_str
        }
    except Exception as e:
        return None

# --- STEP 1: CHECK OFFICIAL SEC REPORTS FOR ALL 22 STOCKS (FREE & UNLIMITED) ---
print("Checking official SEC EDGAR financial filings...")
cik_map = get_sec_cik_map()

for ticker in TICKERS:
    cik = cik_map.get(ticker.upper())
    if not cik:
        continue
    
    sec_data = get_latest_sec_financials(cik)
    if sec_data and sec_data["filed"]:
        sec_id = f"{ticker}_SEC_{sec_data['filed']}"
        if sec_id not in memory["sec_reports"]:
            print(f"New SEC filing found for {ticker} (Filed {sec_data['filed']})!")
            sec_msg = (
                f"📑 **Official SEC Filing Update: {ticker}** (Filed {sec_data['filed']})\n"
                f"• **Cash & Equivalents:** {sec_data['cash']}\n"
                f"• **Total / Long-Term Debt:** {sec_data['debt']}\n"
                f"• **Net Income:** {sec_data['net_income']}\n"
                f"• **Operating Cash Flow:** {sec_data['operating_cash_flow']}\n"
                f"• **CapEx (Subtract from OCF for Free Cash Flow):** {sec_data['capex']}"
            )
            send_to_discord(sec_msg)
            memory["sec_reports"].append(sec_id)
            with open(MEMORY_FILE, "w") as f:
                json.dump(memory, f, indent=2)

# --- STEP 2: CHECK EARNINGS CALL TRANSCRIPTS (24 CHECKS/DAY LIMIT) ---
for ticker in TICKERS:
    if checks_today >= MAX_DAILY_CHECKS:
        print("Reached daily free Alpha Vantage limit (24 checks). Will continue tomorrow!")
        break

    for year in YEARS_TO_CHECK:
        for quarter in QUARTERS:
            if checks_today >= MAX_DAILY_CHECKS:
                break

            call_id = f"{ticker}_{year}_Q{quarter}"
            if call_id in memory["read_calls"]:
                continue

            params = {
                "function": "EARNINGS_CALL_TRANSCRIPT",
                "symbol": ticker,
                "quarter": f"{year}Q{quarter}",
                "apikey": av_key
            }
            response_json = requests.get(BASE_URL, params=params).json()
            checks_today += 1
            time.sleep(1.5)

            if "Information" in response_json or "Note" in response_json:
                print("Alpha Vantage daily limit reached.")
                checks_today = MAX_DAILY_CHECKS
                break

            if "transcript" not in response_json or not response_json["transcript"]:
                continue

            print(f"Found new call! Reading {call_id}...")

            market_cap_note = "Not available in transcript"
            if checks_today < MAX_DAILY_CHECKS:
                ov_params = {
                    "function": "OVERVIEW",
                    "symbol": ticker,
                    "apikey": av_key
                }
                ov_data = requests.get(BASE_URL, params=ov_params).json()
                checks_today += 1
                time.sleep(1.5)
                
                if "MarketCapitalization" in ov_data and ov_data["MarketCapitalization"].isdigit():
                    curr_mc = int(ov_data["MarketCapitalization"])
                    curr_mc_b = round(curr_mc / 1_000_000_000, 2)
                    prev_mc = memory["market_caps"].get(ticker)
                    
                    if prev_mc:
                        diff = "UP" if curr_mc > prev_mc else "DOWN"
                        prev_mc_b = round(prev_mc / 1_000_000_000, 2)
                        market_cap_note = f"${curr_mc_b}B ({diff} from ${prev_mc_b}B last recorded quarter)"
                    else:
                        market_cap_note = f"${curr_mc_b}B (First quarter tracked — will compare next quarter)"
                    
                    memory["market_caps"][ticker] = curr_mc

            full_text = "\n".join([f"{line['speaker']}: {line['content']}" for line in response_json["transcript"]])

            prompt = f"""
            Analyse this earnings call transcript for {ticker} ({year} Q{quarter}).
            Extract ONLY the following 6 items using clear bullet points. If a number is not mentioned in the call, write "Not mentioned on call (see SEC Filing update)".

            1. **Revenue Growth (YoY %):** State the exact year-over-year revenue growth percentage.
            2. **Market Cap:** Use this data: {market_cap_note} (Also mention if management referenced share buybacks or valuation on the call).
            3. **Cash & Debt Position:** State total cash/equivalents and total debt, and whether each is UP or DOWN compared to the previous quarter.
            4. **Net Income:** State the quarterly net income (GAAP or Non-GAAP as stated) and whether it is UP or DOWN compared to the previous quarter.
            5. **Free Cash Flow (FCF):** State the quarterly free cash flow and whether it is UP or DOWN compared to the previous quarter.
            6. **Key CEO Highlights & Exact Quotes:** Bullet the most important strategic points the CEO shared, and underneath each point include the **exact word-for-word quote** from the transcript in quotation marks.

            Transcript:
            {full_text[:100000]}
            """
            
            ai_text = ask_gemini(prompt)
            if not ai_text:
                print(f"Skipping {call_id} for today due to Google traffic.")
                continue
            
            header = f"📊 **{ticker} — {year} Q{quarter} Earnings Call Breakdown**\n\n"
            send_to_discord(header + ai_text)

            memory["read_calls"].append(call_id)
            with open(MEMORY_FILE, "w") as f:
                json.dump(memory, f, indent=2)
