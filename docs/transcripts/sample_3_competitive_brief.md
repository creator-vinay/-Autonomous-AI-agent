# Sample run 3: Competitive-landscape brief from public web data (Appendix A prompt)

- Recorded: 2026-12-05 05:02 UTC by `scripts/record_transcripts.py`
- Real Gemini and real web search. The output below is not edited.

## Console output

```text
$ python -m agent.runner "Produce a short competitive-landscape brief for Zerodha using public web data"
[log] WARNING Gemini attempt 1/3 failed: LLMQuotaExhaustedError (retryable=False)
[log] WARNING Daily quota used up for gemini-3.6-flash -> switching to fallback model gemini-3.5-flash-lite

============================== PLAN (made before execution) ==============================
GOAL       : Produce a short competitive-landscape brief for Zerodha using public web data
OBJECTIVE  : Produce a competitive landscape brief for Zerodha using public web data.
TOPICS     : Zerodha overview, Zerodha competitors, Indian stock broker market share
CALCULATION: not needed
PLANNER    : gemini-3.5-flash-lite | corrections: 0
PROGRESS   : 0/3 completed, 3 pending

PLAN
  [PENDING  ] T1 web_search after: -        Search for Zerodha's current business model, market position, and key offerings.
              input   : Zerodha business model market position overview
              expects : Summary of Zerodha's current market position and core services.
  [PENDING  ] T2 web_search after: -        Search for Zerodha's main competitors in the Indian stock brokerage industry.
              input   : top competitors of Zerodha in India stock brokerage
              expects : List of major competitors such as Groww, Angel One, Upstox.
  [PENDING  ] T3 web_search after: T1, T2   Search for recent market share and financial metrics comparing Zerodha and its top competitors.
              input   : Zerodha vs competitors market share financial metrics India
              expects : Data points on user counts, active clients, and market share distribution.

============================== EXECUTION (live) ==============================
  [live] Plan created: 3 tasks by gemini-3.5-flash-lite (0 correction(s))
  [live] T1 RUNNING (attempt 1): Search for Zerodha's current business model, market position, and key offerings.
[log] WARNING Search failed (NoResultsError) for query 'Zerodha business model market position overview'
  [live] T1 web_search('Zerodha business model market position overview') -> FAILED NoResultsError: no results found (the query may be too narrow, or engines refused the request) [5.8s]
  [live] T1 attempt 1 failed with NoResultsError: no results found (the query may be too narrow, or engines refused the request) -> recovery: retry_same (same query after 2s)
  [live] T1 RUNNING (attempt 2): Search for Zerodha's current business model, market position, and key offerings.
[log] WARNING Search failed (NoResultsError) for query 'Zerodha business model market position overview'
  [live] T1 web_search('Zerodha business model market position overview') -> FAILED NoResultsError: no results found (the query may be too narrow, or engines refused the request) [5.1s]
  [live] T1 attempt 2 failed with NoResultsError: no results found (the query may be too narrow, or engines refused the request) -> recovery: revise_input (new query: 'Zerodha business model market position')
  [live] T1 RUNNING (attempt 3): Search for Zerodha's current business model, market position, and key offerings.
  [live] T1 web_search('Zerodha business model market position') -> ok [2.8s]
  [live] T1 COMPLETED: 5 result(s): dishaclarity.com, startuptalky.com, indianstartuptimes.com, valueforstartups.in, iemcases.iem.edu.in
  [live] T2 RUNNING (attempt 1): Search for Zerodha's main competitors in the Indian stock brokerage industry.
  [live] T2 web_search('top competitors of Zerodha in India stock brokerage') -> ok [6.4s]
  [live] T2 COMPLETED: 5 result(s): forbes.com, brokerchooser.com, dhan.co, markets.apistemic.com, cbinsights.com
  [live] T3 RUNNING (attempt 1): Search for recent market share and financial metrics comparing Zerodha and its top competitors.
[log] WARNING Search failed (NoResultsError) for query 'Zerodha vs competitors market share financial metrics India'
  [live] T3 web_search('Zerodha vs competitors market share financial metrics India') -> FAILED NoResultsError: no results found (the query may be too narrow, or engines refused the request) [6.5s]
  [live] T3 attempt 1 failed with NoResultsError: no results found (the query may be too narrow, or engines refused the request) -> recovery: retry_same (same query after 2s)
  [live] T3 RUNNING (attempt 2): Search for recent market share and financial metrics comparing Zerodha and its top competitors.
  [live] T3 web_search('Zerodha vs competitors market share financial metrics India') -> ok [3.2s]
  [live] T3 COMPLETED: 5 result(s): forbes.com, markets.apistemic.com, cbinsights.com, economictimes.indiatimes.com, tracxn.com

============================== RESULT ==============================
GOAL       : Produce a short competitive-landscape brief for Zerodha using public web data
OBJECTIVE  : Produce a competitive landscape brief for Zerodha using public web data.
TOPICS     : Zerodha overview, Zerodha competitors, Indian stock broker market share
CALCULATION: not needed
PLANNER    : gemini-3.5-flash-lite | corrections: 0
PROGRESS   : 3/3 completed

PLAN
  [COMPLETED] T1 web_search after: -        Search for Zerodha's current business model, market position, and key offerings.
              input   : Zerodha business model market position overview
              expects : Summary of Zerodha's current market position and core services.
              recovery: attempt 1 NoResultsError -> retry_same (same query after 2s) [recovered]
              recovery: attempt 2 NoResultsError -> revise_input (new query: 'Zerodha business model market position') [recovered]
              result  : 5 result(s): dishaclarity.com, startuptalky.com, indianstartuptimes.com, valueforstartups.in, iemcases.iem.edu.in (19.8s, 3 attempt(s))
  [COMPLETED] T2 web_search after: -        Search for Zerodha's main competitors in the Indian stock brokerage industry.
              input   : top competitors of Zerodha in India stock brokerage
              expects : List of major competitors such as Groww, Angel One, Upstox.
              result  : 5 result(s): forbes.com, brokerchooser.com, dhan.co, markets.apistemic.com, cbinsights.com (6.4s, 1 attempt(s))
  [COMPLETED] T3 web_search after: T1, T2   Search for recent market share and financial metrics comparing Zerodha and its top competitors.
              input   : Zerodha vs competitors market share financial metrics India
              expects : Data points on user counts, active clients, and market share distribution.
              recovery: attempt 1 NoResultsError -> retry_same (same query after 2s) [recovered]
              result  : 5 result(s): forbes.com, markets.apistemic.com, cbinsights.com, economictimes.indiatimes.com, tracxn.com (11.8s, 2 attempt(s))

OUTCOME    : complete
USAGE      : 41.6s, 6 tool calls, 2 Gemini requests incl. planning and retries (limits: {'max_seconds': 300, 'max_tool_calls': 20, 'max_llm_requests': 15})
LOG FILE   : logs/run-20261205-050233-87484133.jsonl
```

## Final report (Markdown, as produced by the agent)

## Research report

**Goal:** Produce a short competitive-landscape brief for Zerodha using public web data  
**Objective:** Produce a competitive landscape brief for Zerodha using public web data.  
**Outcome:** Complete: every planned task finished (3/3 completed)  
**Run:** 87484133, 2026-12-05 05:03 UTC

### Answer

The plan for this goal had no calculation or analysis step, so no written answer was produced. The search evidence is listed below.

### Evidence

#### T1: Search for Zerodha's current business model, market position, and key offerings.

Query: "Zerodha business model market position" (revised from "Zerodha business model market position overview")

- [1] **Zerodha: SWOT analysis, business model & marketing strategy**: Oct 31, 2026 · Zerodha SWOT analysis, business model and marketing strategy (4Ps) explained — strengths, weaknesses, opportunities, threats, revenue streams and campaigns.
- [2] **Zerodha Business Model & Revenue Breakdown: How Zerodha Makes ...Zerodha Startup Deep Dive: Business Model, Funding, RisksZerodha Business Model — How Zerodha Makes Money & ₹4,700Cr ...THE BUSINESS...**: Zerodha is an Indian fintech startup that has been shaking up the conventional brokerage sector since its founding in 2010 by brothers Nithin Kamath and Nikhil Kamath. The company's name represents its objective to remove hurdles and democratize finance. It is a mix of "Zero" and "Rodha," the San...
- [3] **Zerodha Startup Deep Dive: Business Model, Funding, Risks**: Oct 26, 2026 · Zerodha deep dive: Discount stockbroking startup in India. Business model, funding, competitors and risks explained for founders and investors.
- [4] **Zerodha Business Model — How Zerodha Makes Money & ₹4,700Cr ...**: Zerodha runs on a high-volume, low-fee-per-transaction model that generates extraordinary aggregate margins because the cost structure is almost entirely fixed.
- [5] **THE BUSINESS MODEL OF ZERODHA**: Overall, Zerodha's business model is based on providing cost-effective and technology-enabled business solutions while focusing on transparency, education and customer experience to empower retail investors in the Indian financial market.

#### T2: Search for Zerodha's main competitors in the Indian stock brokerage industry.

Query: "top competitors of Zerodha in India stock brokerage"

- [6] **Zerodha Competitors And Alternatives In 2026 - Forbes**: Dec 12, 2024 · As a leader in the low-cost brokerage market, Zerodha is transforming how individual investors interact with equities and mutual funds. With millions of users since its launch, Zerodha is renowned ...
- [7] **Zerodha Alternatives for 2026 - BrokerChooserTop 10 best Stock Brokers in India 2026 by NSE active clientsTop Zerodha Competitors & LookalikesTop Zerodha Alternatives, Competitors - CB InsightsZero...**: Interested in what others think? Here's how many people chose these brokers, which are the best alternatives to Zerodha, at BrokerChooser in the last 6 months. See full list on brokerchooser.com When we say a given online broker is a good alternative to Zerodha we mean that these brokers are simi...
- [8] **Top 10 best Stock Brokers in India 2026 by NSE active clients**: Apr 10, 2026 · Compare India's top 10 stock brokers in 2026 - Zerodha, Groww, Angel One, Dhan & more. Brokerage fees, features & who each broker suits best. Find your fit.
- [9] **Top Zerodha Competitors & Lookalikes**: Discover Zerodha's top competitors in 2026: Upstox, HDFC securities, 5paisa. Get real-time competitive intelligence and market analysis. Updated hourly with semantic AI.
- [10] **Top Zerodha Alternatives, Competitors - CB Insights**: Explore Zerodha's alternatives and competitors. R.B.K Share Broking R.B.K Share Broking operates as a financial services company specialising in the securities market. It offers a range of services, including trading in bombay stock exchange (BSE) and national stock exchange (NSE), depository ser...

#### T3: Search for recent market share and financial metrics comparing Zerodha and its top competitors.

Query: "Zerodha vs competitors market share financial metrics India"

- [6] **Zerodha Competitors And Alternatives In 2026 - Forbes**: Dec 12, 2024 · Explore the distinctive offerings and market positions of the significant competitors to Zerodha's hegemony, and know which one suit your investment style.
- [9] **Top Zerodha Competitors & Lookalikes**: Discover Zerodha's top competitors in 2026: Upstox, HDFC securities, 5paisa. Get real-time competitive intelligence and market analysis. Updated hourly with semantic AI.
- [10] **Top Zerodha Alternatives, Competitors - CB Insights**: Explore Zerodha's alternatives and competitors. R.B.K Share Broking R.B.K Share Broking operates as a financial services company specialising in the securities market. It offers a range of services, including trading in bombay stock exchange (BSE) and national stock exchange (NSE), depository ser...
- [11] **zerodha market share: Latest News & Videos, Photos about ...**: 22 hours ago · zerodha market share Latest Breaking News, Pictures, Videos, and Special Reports from The Economic Times. zerodha market share Blogs, Comments and Archive News on Economictimes.com
- [12] **Zerodha - 2026 Company Profile, Team, Competitors ... - TracxnBest Zerodha Alternatives & Competitors (2026) \| CompWorthZerodha Analysis & Market Share Overview \| Similarweb**: Nov 18, 2026 · Zerodha is an unfunded company based in Bengaluru (India), founded in 2010. It operates as a Broker-based online trading and investment platform. Zerodha has not raised any funding yet, with a current valuation of $ \*\*\*\*\*. The company has 365 active competitors, including 24 funded...

### Gaps and limitations

- Every planned task completed.
- Evidence comes from search-result snippets; the full pages were not read.
- Search results depend on the search engines at run time and can differ between runs.

### How the agent worked

| Task | Tool | Status | Attempts | Time | Result |
|---|---|---|---|---|---|
| T1 | web_search | completed | 3 | 19.8s | 5 result(s): dishaclarity.com, startuptalky.com, indianstartuptimes.com, valueforstartups.in, iemcases.iem.edu.in |
| T2 | web_search | completed | 1 | 6.4s | 5 result(s): forbes.com, brokerchooser.com, dhan.co, markets.apistemic.com, cbinsights.com |
| T3 | web_search | completed | 2 | 11.8s | 5 result(s): forbes.com, markets.apistemic.com, cbinsights.com, economictimes.indiatimes.com, tracxn.com |

Recovery steps:

- T1 attempt 1: NoResultsError (no results found (the query may be too narrow, or engines refused the request)) -> retry_same (same query after 2s), recovered
- T1 attempt 2: NoResultsError (no results found (the query may be too narrow, or engines refused the request)) -> revise_input (new query: 'Zerodha business model market position'), recovered
- T3 attempt 1: NoResultsError (no results found (the query may be too narrow, or engines refused the request)) -> retry_same (same query after 2s), recovered

### Sources

- [1] Zerodha: SWOT analysis, business model & marketing strategy. <https://dishaclarity.com/companies/zerodha> (found by T1)
- [2] Zerodha Business Model & Revenue Breakdown: How Zerodha Makes ...Zerodha Startup Deep Dive: Business Model, Funding, RisksZerodha Business Model — How Zerodha Makes Money & ₹4,700Cr ...THE BUSINESS.... <https://startuptalky.com/zerodha-business-model/> (found by T1)
- [3] Zerodha Startup Deep Dive: Business Model, Funding, Risks. <https://www.indianstartuptimes.com/startup-deep-dive/zerodha-deep-dive/> (found by T1)
- [4] Zerodha Business Model — How Zerodha Makes Money & ₹4,700Cr .... <https://valueforstartups.in/02-zerodha> (found by T1)
- [5] THE BUSINESS MODEL OF ZERODHA. <https://iemcases.iem.edu.in/wp-content/uploads/2026/03/CERBC0007.pdf> (found by T1)
- [6] Zerodha Competitors And Alternatives In 2026 - Forbes. <https://www.forbes.com/advisor/in/investing/zerodha-competitors/> (found by T2, T3)
- [7] Zerodha Alternatives for 2026 - BrokerChooserTop 10 best Stock Brokers in India 2026 by NSE active clientsTop Zerodha Competitors & LookalikesTop Zerodha Alternatives, Competitors - CB InsightsZero.... <https://brokerchooser.com/broker-reviews/zerodha-review/zerodha-alternatives> (found by T2)
- [8] Top 10 best Stock Brokers in India 2026 by NSE active clients. <https://dhan.co/blog/news/top-10-best-stock-brokers-in-india/> (found by T2)
- [9] Top Zerodha Competitors & Lookalikes. <https://markets.apistemic.com/companies/zerodha-5dmqg> (found by T2, T3)
- [10] Top Zerodha Alternatives, Competitors - CB Insights. <https://www.cbinsights.com/company/zerodha/alternatives-competitors> (found by T2, T3)
- [11] zerodha market share: Latest News & Videos, Photos about .... <https://economictimes.indiatimes.com/topic/zerodha-market-share> (found by T3)
- [12] Zerodha - 2026 Company Profile, Team, Competitors ... - TracxnBest Zerodha Alternatives & Competitors (2026) \| CompWorthZerodha Analysis & Market Share Overview \| Similarweb. <https://tracxn.com/d/companies/zerodha/__Y4-fhCi16ZqSaeZkThbyWjKzwKenQDuplhlZ7wpglBU> (found by T3)

### Run details

- Planner model: gemini-3.5-flash-lite
- Usage: 41.6s, 6 tool calls, 2 Gemini requests (incl. planning and retries); limits: {'max_seconds': 300, 'max_tool_calls': 20, 'max_llm_requests': 15}
- Log file: logs/run-20261205-050233-87484133.jsonl
- This report was assembled from the run's trace by code; no extra LLM call was made.
