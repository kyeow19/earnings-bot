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

# Automatically check current year and next year
current_year = datetime.date.today().year
YEARS_TO_CHECK = [str(current_year), str(current_year + 1)]
QUARTERS = ["1", "2", "3", "4"]

# Load your secret keys
av_key = os.environ["AV_KEY"]
gemini_key = os.environ["GEMINI_KEY"]
discord_url = os.environ["DISCORD_URL"]

client = genai.Client(api_key=gemini_key)

# Load memory (tracks read calls AND previous market caps)
MEMORY_FILE = "memory.json"
if os.path.exists(MEMORY_FILE):
    with open(MEMORY_FILE, "r") as f:
        memory = json.load(f)
else:
    memory = {"read_calls": [], "market_caps": {}}

checks_today = 0
MAX_DAILY_CHECKS = 24
BASE_URL = "https://www." + "alphavantage.co" + "/query"

def send_to_discord(text):
    chunks = [text[i:i+1900] for i in range(0, len(text), 1900)]
    for chunk in chunks:
        requests.post(discord_url, json={"content": chunk})
        time.sleep(0.5)

for ticker in TICKERS:
    if checks_today >= MAX_DAILY_CHECKS:
        print("Reached daily free limit (24 checks). Will continue tomorrow!")
        break

    for year in YEARS_TO_CHECK:
        for quarter in QUARTERS:
            if checks_today >= MAX_DAILY_CHECKS:
                break

            call_id = f"{ticker}_{year}_Q{quarter}"
            if call_id in memory["read_calls"]:
                continue

            # 1. Fetch transcript safely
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

            # 2. Check Market Cap & compare to previous quarter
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

            # 3. Combine spoken lines
            full_text = "\n".join([f"{line['speaker']}: {line['content']}" for line in response_json["transcript"]])

            # 4. Ask Gemini for your exact 6 items (with automatic retry if server is busy)
            prompt = f"""
            Analyse this earnings call transcript for {ticker} ({year} Q{quarter}).
            Extract ONLY the following 6 items using clear bullet points. If a number is not mentioned in the call, write "Not mentioned on call".

            1. **Revenue Growth (YoY %):** State the exact year-over-year revenue growth percentage.
            2. **Market Cap:** Use this data: {market_cap_note} (Also mention if management referenced share buybacks or valuation on the call).
            3. **Cash & Debt Position:** State total cash/equivalents and total debt, and whether each is UP or DOWN compared to the previous quarter.
            4. **Net Income:** State the quarterly net income (GAAP or Non-GAAP as stated) and whether it is UP or DOWN compared to the previous quarter.
            5. **Free Cash Flow (FCF):** State the quarterly free cash flow and whether it is UP or DOWN compared to the previous quarter.
            6. **Key CEO Highlights & Exact Quotes:** Bullet the most important strategic points the CEO shared, and underneath each point include the **exact word-for-word quote** from the transcript in quotation marks.

            Transcript:
            {full_text[:100000]}
            """
            
            ai_response = None
            for attempt in range(3):
                try:
                    ai_response = client.models.generate_content(
                        model="gemini-3.5-flash-lite",
                        contents=prompt,
                    )
                    break
                except Exception as e:
                    print(f"Server busy (attempt {attempt + 1}/3), waiting 15s...")
                    time.sleep(15)
            
            if not ai_response:
                print(f"Skipping {call_id} for today due to Google traffic.")
                continue
            
            # 5. Send to Discord
            header = f"📊 **{ticker} — {year} Q{quarter} Earnings Breakdown**\n\n"
            send_to_discord(header + ai_response.text)

            # 6. Save progress to memory
            memory["read_calls"].append(call_id)
            with open(MEMORY_FILE, "w") as f:
                json.dump(memory, f, indent=2)
