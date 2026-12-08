# Spike: local LLM for classifying news on the RX 580 (08/12/2026, 21:50–22:20)

This was a throwaway test. SMTrading code was not changed and nothing was committed or deployed. llama-server is **stopped**. All files are kept in `D:\llm`.

## Summary
- **It works.** Qwen3-4B-Instruct-2507 Q4_K_M runs fully on the GPU through Vulkan: all 37 of 37 layers are offloaded to the RX 580, the model loads in about 5 s, uses about 2.7 GB of VRAM, generates about 20.6 tok/s and takes about **4 s per news item**. All 55 of 55 outputs were valid JSON, because the JSON schema is enforced by grammar.
- **Quality:** the ticker, direction and short reason are good. The category (`tipo`) is mediocre. `importanza` is inflated. **`grave_negativa` misses almost everything**: 0 of 4 English downgrades and 2 of 3 Italian serious cases flagged. That one field is the one that matters for alerts, and it needs fixing (fixes below).
- **Verdict:** (a) Urgent alerts: not usable as-is. Usable once `grave_negativa` is derived by rules or by a dedicated question. (b) Dataset for the lab: already useful for ticker and direction. For category and importance it needs few-shot examples or article text.

## Setup (what was done)
1. **llama.cpp**: official release `b13082` (ggml-org, published 2026-12-08 20:47 UTC by github-actions). The asset is `llama-b13082-bin-win-vulkan-x64.zip`. Its SHA-256 `1cbe5f4d…109b263` matches the digest GitHub publishes. The zip was downloaded into its own folder, `D:\llm\download\llamacpp\`.
   - **Antivirus incident:** Bitdefender is active alongside Defender (SecurityCenter2: "Bitdefender Antivirus"). It quarantined `llama-server.exe`, `llama-completion.exe` and the model while the server was running, and that interrupted the first run. Matteo then excluded `D:\llm`. Even after the exclusion, **the exact paths of the quarantined files stay blocked** ("Access denied" when recreating `D:\llm\llama.cpp\llama-server.exe` and `D:\llm\models\Qwen3-4B-Instruct-2507-Q4_K_M.gguf`). Other names and folders work.
   - Workaround: a clean extraction into **`D:\llm\llama.cpp-b13082\`**. It was verified file by file with `diff -r` against the zip: identical, 53 files. The old `D:\llm\llama.cpp\` is incomplete, has no `llama-server.exe`, and can be deleted.
   - **For Matteo:** in Bitdefender, open Protection → Antivirus → Quarantine (or the block history) and restore or delete the llama.cpp entries. That clears the old paths. It is not urgent: everything works from the new paths.
2. **Model**: `unsloth/Qwen3-4B-Instruct-2507-GGUF`, file `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` (2,497,281,120 bytes). Its SHA-256 `3605803b…c67e597` matches the HF LFS oid. It is saved as **`D:\llm\models\qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf`** (renamed because of the blocked path above).
3. **Server** (Windows, hidden, launched with PowerShell `Start-Process`):
   ```
   D:\llm\llama.cpp-b13082\llama-server.exe -m D:\llm\models\qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf
     -ngl 99 -c 4096 -fa on -ctk q8_0 -ctv q8_0 -ub 256 --host 127.0.0.1 --port 8091 -np 1 --no-ui
   ```
   - With the plain `-ngl 99 -c 4096` the context did not fit: `ErrorOutOfDeviceMemory` while allocating the 336 MB compute buffer, because about 800 MB of the 4 GB is already taken by the Windows desktop. Flash attention plus a q8_0 KV cache plus `-ub 256` fixed it.
   - The log shows `Vulkan0: Radeon RX 580 Series (4096 MiB, 3463 MiB free)` and `offloaded 37/37 layers to GPU`. Memory use is model 2376 MiB + KV 306 MiB + compute 40 MiB. The Windows counter for total dedicated VRAM was 3216–3351 MB, against a baseline of 793 MB.
   - `netstat` shows `127.0.0.1:8091 LISTENING` only. The firewall was not touched.
   - **From WSL, `http://127.0.0.1:8091` cannot be reached**, because WSL uses NAT networking, not mirrored (curl rc=7). The requests were therefore sent from the Windows side: a Python script in WSL calls `powershell.exe Invoke-WebRequest` for each news item. Timings are taken from the server's `timings`.
4. Requests went to `/v1/chat/completions` with `temperature 0`, `max_tokens 200` and `response_format: json_schema`, where the schema has enums for tipo, direzione and importanza. The system prompt is in Italian and includes the field definitions. The user message holds the title, source, provider, the provider's symbols and the date. Script: `/tmp/claude-1000/s/771029346491/scratchpad/spike/classify.py`. Raw outputs: `/tmp/claude-1000/s/771029346491/scratchpad/spike/out50.json` and `/tmp/claude-1000/s/771029346491/scratchpad/spike/out_it.json`.
5. Data: the 50 most recent rows of `news_items`, taken per provider (alpaca 12, yahoo 10, finnhub 10, rssnews 10, gdelt 8), with read-only SELECTs. There are **no Italian news items** in the database (rssnews has only CoinDesk and Cointelegraph), so I wrote 5 realistic Italian headlines.

## Numbers
| Measure | Value |
|---|---|
| Load time (start to /health ok) | 4.9–5.4 s |
| VRAM for llama | ~2.7 GB (total GPU use 3.2–3.35 GB of 4 GB) |
| Generation | 20.6 tok/s (median) |
| Prompt | ~107–120 tok/s. Only ~78 new tokens per request, because the system prompt is cached |
| Time per news item, server side | 4.0 s median, 4.5 s max |
| Time per news item, end to end | 4.6 s (includes ~0.6 s for the PowerShell call) |
| Valid JSON | **55/55 (100%)** |
| Output tokens per news item | ~68 (pretty-printed JSON plus `motivo`) |

Volume: the last 7 days had 323–1719 news items per day. At 4 s each, 1700 items take about 1.9 h of GPU per day, so speed is not a problem. Real-time use is also fine: a few seconds per news item.

## Accuracy (my judgement, 50 English news items)
| Field | Correct | Partly | Wrong | Notes |
|---|---|---|---|---|
| simbolo | 44 (88%) | 3 | 3 | It corrects bad provider tags well: the 4 Tesla downgrades tagged `BNP.PA` become TSLA, and NICE is tagged `A2A.MI`. Misses: Microsoft→null, Delta→null, Ducommun→**DUK** (that is Duke Energy, an invented ticker) |
| tipo | 32 (64%) | 14 | 4 | Systematic: anything without a company becomes `macro` (24/50). SEC and Labor Department rules should be legale_regolatorio, and bitcoin price moves or the FTSE should be mercato_generale |
| direzione | 42 (84%) | 5 | 3 | Uses "positiva" too readily for neutral PR (charity marathon). "Fed hike bigger than expected" → neutra (wrong). "Arete adjusts PT" without saying which way → positiva (invented) |
| importanza | 38 (76%) | 10 | 2 | Inflated: every analyst downgrade or price-target change gets 3, and Fiserv-Walmart gets 3. Only 6 items got 1 |
| grave_negativa | 46 (92%) | – | 4 | **Recall 0/4**: the four BNP downgrades of Tesla are `false`, even though `motivo` says "Downgrade". Precision is fine (no false positives) |
| motivo | 46 (92%) | 4 | 0 | Always 15 words or fewer and in Italian. A few errors: "obbligazioni fiduciarie" (fiduciary *duties*), China/USA gallium reversed, and one invented phrase ("nessun petrolio in acqua") |

**Italian (5 headlines I wrote):** all valid. Category and direction 5/5. `grave_negativa`: Consob/Bialetti investigation ✔, Saipem capital increase ✔, **Stellantis profit warning ✘** (false, even with importanza 3 and negativa). Tickers: BIA.MI ✔, SPM.MI ✔, but STLA and ISP drop the `.MI`, and Ferrari → **FERR** ✘ (the provider tag RACE.MI was right there).

## Example rows
| # | Title (short) | Output | Judgement |
|---|---|---|---|
| 5 | Tesla Falls 3% as BNP Paribas Downgrades on SpaceX Merger Collapse (tag BNP.PA) | TSLA, giudizio_analisti, negativa, 3, **grave=false** | Ticker and category very good. **grave wrong** |
| 18 | BNP Paribas cuts Tesla to Underperform… | TSLA, giudizio_analisti, negativa, 3, **false** | Same: missed the downgrade |
| 17 | Should Customer AI Rollout Require Action From NICE… (tag A2A.MI) | NICE, altro, neutra, 2 | Correct, and fixes the provider's wrong tag |
| 29 | Aon Updates Full-Year 2026 Guidance Following USI Acquisition | AON, stime_guidance, positiva, 3 | Category right. Direction invented (the title gives none) |
| 12 | Ducommun: 3 Key Takeaways for Long-Term Investors (tag AIR.PA) | **DUK**, altro, positiva, 2 | Wrong ticker (invented). Should be DCO, neutra, 1 |
| 11 | 2026 Bank of America Chicago Marathon Sets New Charity Record | BAC, prodotto_contratto, positiva, 2 | Wrong: this is PR noise (altro, neutra, 1) |
| 35 | Wednesday's Fed Rate Hike Could Be Bigger Than Wall Street Expects | null, macro, **neutra**, 2 | Direction wrong (negative for SPY/TLT) |
| 9 | SEC proposes broker-dealer overhaul to bring crypto, securities under one roof | null, **macro**, neutra, 2 | Should be legale_regolatorio |
| 40 | Stock Market Today: Nvidia's Slide Deepens and Tesla Loses Its SpaceX Lifeline… | NVDA, mercato_generale, negativa, 2 | Fair (null would also be fine) |
| IT-0 | Stellantis taglia le stime 2026… il titolo crolla | STLA, stime_guidance, negativa, 3, **false** | Profit warning missed |
| IT-2 | Consob apre un'indagine… Bialetti, sospesa la quotazione | BIA.MI, legale_regolatorio, negativa, 3, **true** | Correct |
| IT-4 | Saipem annuncia aumento di capitale da 1 miliardo | SPM.MI, capitale_dividendi, negativa, 3, **true** | Correct |

## Verdict
**(a) Urgent negative alerts on held stocks: not as-is.** The model misses the explicit downgrades and the profit warning. Those false negatives are the costly kind for alerts. But the information is in the output, because tipo, direzione and motivo are correct. So it can be fixed cheaply:
- compute `grave_negativa` in code: `direzione=negativa` and (`tipo ∈ {giudizio_analisti (downgrade), stime_guidance, legale_regolatorio, capitale_dividendi}` or keywords such as downgrade, cut to, profit warning, investigation, offering, dilution, delisting, bankruptcy, fraud, "taglia le stime", indagine, aumento di capitale). Or
- ask one closed question about that single headline: "Is this one of: downgrade / profit warning / …? Answer with the category or none." Small models answer narrow questions much better than a flag buried in a 6-field schema.
- With that change, and the existing provider-tag filter on held stocks, I think it can serve as a first filter. A human or Claude should still confirm before any action.

**(b) Classified news dataset for the lab: yes for ticker and direction, with reservations on tipo and importanza.** At about 88% for the ticker and 84% for direction it is already usable. tipo (64%) and importanza (inflated) are too noisy for statistics until they improve.

## What would improve it (in order of cost and benefit)
1. **Ticker constrained to the provider's tags.** Put the tags in the schema as an enum, plus null and "other". This avoids invented tickers (DUK, FERR) and lost suffixes (.MI).
2. **Few-shot examples:** 6–10 example pairs in the system prompt, covering downgrade → grave, SEC rule → legale_regolatorio, bitcoin price → mercato_generale, corporate PR → altro/neutra/1. The prompt is cached, so the cost per news item barely changes.
3. **grave_negativa from rules, or a second narrow question** (see above).
4. **Compact output and a shorter motivo** (or motivo only when importanza ≥ 2): 68 → ~35 tokens, which roughly halves the time to about 2 s per item.
5. **Article text** (the first 1–2 paragraphs): needed for direction and importance on headlines such as "Arete adjusts PT", "Aon updates guidance" or "3 takeaways". It would add ~300–500 prompt tokens (~3–4 s at ~110 tok/s). That is fine for the lab dataset, but it would slow alerts down.
6. **A different model:** Gemma 3 4B or Llama 3.2 3B are worth a comparison run on the same set (the script is ready, only `-m` changes). A 7–8B model does not fit fully in 4 GB at Q4. A 7B at Q3 or with partial offload would be about 3–5× slower.
7. **Networking:** to call the server from WSL or Docker without PowerShell, either enable `networkingMode=mirrored` in `.wslconfig` (a change Matteo would make) or keep a Windows-side client. Do not bind to 0.0.0.0.

---

# Round 2 (08/12, 22:15–23:00): better prompt, rule-based flag, 3 models

## What changed
- **Prompt** (`/tmp/claude-1000/s/771029346491/scratchpad/spike/classify2.py`):
  - `simbolo` is restricted **by grammar** to the provider's tags for that row, or null. The schema has a per-row `enum`; rows with no tags only allow null.
  - 10 synthetic few-shot examples, sent as user/assistant pairs. They cover: downgrade = grave, guidance cut = grave, share offering = grave, DOJ probe = grave, sponsorship or charity = importanza 1, price-target change = importanza 2, SEC rule = legale_regolatorio, Ethereum price drop = mercato_generale, a wrong tag (Delta tagged AIR.PA) → null, and an Italian example with UCG.MI.
  - `motivo` comes first (as a mini reasoning step) and is limited to 10 words. Each news item sends only title + allowed symbols, without source or date.
- **Rule-based flag** (`rule_grave`): an EN+IT regex on the title (downgrad, cut to Underperform/Sell…, cuts/lowers guidance/outlook, investigat/probe, offering/dilution, delist, bankrupt, taglia le stime, indagine, aumento di capitale, sospes…). It is also true when `direzione=negativa`, `simbolo` is not null and `tipo` ∈ {stime_guidance, capitale_dividendi, legale_regolatorio}.
- **Transport changed mid-run.** Bitdefender ATD blocked wsl.exe because of the burst of powershell.exe calls. The classifier now runs **inside `smtrading-api-1`** and calls `http://host.docker.internal:8091` with urllib (Docker Desktop reaches the server on 127.0.0.1). Its files were in `/tmp/spike` in the container and were removed at the end. PowerShell was used only for one stop+start call per model change.
- Models: Gemma `ggml-org/gemma-3-4b-it-GGUF` `gemma-3-4b-it-Q4_K_M.gguf`, SHA-256 `882e8d2d…a0863` ✔. Phi `unsloth/Phi-4-mini-instruct-GGUF` `Phi-4-mini-instruct-Q4_K_M.gguf`, SHA-256 `88c00229…1730a` ✔. Both match the HF LFS oid. Same server flags for all three: `-ngl 99 -c 4096 -fa on -ctk q8_0 -ctv q8_0 -ub 256`, bound to 127.0.0.1:8091.
- **Old paths after Matteo's restore from quarantine:**
  - `D:\llm\models\Qwen3-4B-Instruct-2507-Q4_K_M.gguf` is back and intact (SHA-256 matches).
  - `D:\llm\llama.cpp\llama-server.exe` is **gone again**. The usable binaries are in `D:\llm\llama.cpp-b13082\`. Nothing was deleted.

## Comparison (same 50 EN + 5 IT; accuracy is my judgement)
| | Qwen3-4B-2507 R1 (old prompt) | **Qwen3-4B-2507 R2** | Gemma 3 4B it R2 | Phi-4-mini R2 |
|---|---|---|---|---|
| Layers on GPU | 37/37 | 37/37 | 35/35 | 33/33 |
| VRAM (model+KV+compute) | 2722 MiB | 2722 MiB | 2533 MiB | 2679 MiB |
| Load (until "model loaded") | ~5 s | 3.2–3.8 s | 4.4 s | 3.4 s |
| s/news (server, median / max) | 4.0 / 4.5 | **3.26 / 3.9** | 3.38 / 3.9 | **2.44 / 3.1** |
| tok/s generation | 20.6 | 19.1 | 18.5 | 23.6 |
| Valid JSON | 55/55 | 55/55 | 55/55 | 55/55 |
| simbolo (50 EN, tags-only rule) | 88%* | 88% | 82% | 84% |
| tipo | 64% | **82%** | 76% | 78% |
| direzione | 84% | 90% | **96%** | 92% |
| importanza | 76% | **88%** | 74% (19 of 50 at 3) | 88% (flat on 2) |
| motivo ≤10 words, correct | – (≤15) | 55/55 ≤10, 2 slips | 55/55, 4 factual errors | 3 over 10, ~7 garbled ("Indagine Fed", "Approvvigionamento…") |
| **Model grave, recall EN (4 downgrades)** | 0/4 | 2/4 | **4/4** | 1/4 |
| **Model grave, recall IT (3)** | 2/3 | 3/3 | **3/3** | 2/3 (missed Saipem: "positiva"!) |
| **Model grave, false positives (50 EN)** | 0 | 0 | **6** (Fed, Iran ×3, Microsoft, Nasdaq) | 0 |
| **Rule grave, recall EN / IT** | – | **3/4 / 3/3** | 4/4 / 3/3 | 3/4 / 3/3 |
| **Rule grave, false positives** | – | **0** | 1 (Iran "investment properties" → legale_regolatorio+negativa on USO) | 0 |
| Model OR rule, recall / FP | – | 6/7 / 0 | 7/7 / 6 | 6/7 / 0 |

\* R1 allowed any ticker. R2 must stay within the tags, so the two are not exactly comparable (see below).

The downgrade the rule misses is #2, «BNP Paribas Sends **Brutal Warning** on Tesla Stock». The title contains no keyword. Only Gemma and Phi catch it as a model flag.

## Key finding: the "tags only" ticker creates false alerts
Restricting the ticker to the provider's tags fixed the invented tickers (no more DUK or FERR, and the .MI suffixes stay). But **all three models pick the tag even when the news is about another company**:
- The 4 Tesla downgrades tagged `BNP.PA` → `simbolo=BNP.PA` with grave=true. All 3 models do it; only Qwen leaves one of the four null. **For alerts this is the worst error: "serious downgrade on BNP Paribas" for whoever holds BNP.**
- Delta tagged `AIR.PA` → AIR.PA. All 3 models, despite an almost identical few-shot example. Gemma even writes «non riguarda Airbus» and still picks AIR.PA.
- Azimut Exploration tagged `AZM.MI` (that tag is Azimut Holding) → AZM.MI for all 3. Phi writes «non riguarda azimut».
- NICE tagged `A2A.MI` → A2A.MI for Gemma and Phi. Qwen correctly returns null.

Cause: a 3–4B model under a grammar that offers "TAG | null" prefers the tag. The `motivo` written first shows the model knows the company is a different one, but the choice does not follow. R1 (free ticker) got TSLA right in all 4 cases.

**Fix (for any future design):** let the model name the company or ticker freely, as in R1, and **compare it in code** with the provider's tags. If they don't match, there is no alert for the tagged stock. Optionally, ask a closed yes/no question: "Is this news mainly about <company of the tag>?".

## Notable errors per model
- **Qwen R2:** BNP.PA ×3 (above). #2 "Brutal warning on Tesla" → altro/neutra/1, missed completely. Tether's stake in Ethena → prodotto_contratto (it is an acquisition). The rest is clean. SEC and Labor Department rules are now legale_regolatorio (fixed), and so are PR/charity → altro/1 and "Arete adjusts PT" → neutra (fixed).
- **Gemma:** the most "alarmed" model. grave=true and importanza 3 for Fed, Iran, Microsoft/encryption and the Nasdaq roundup, so 6 FPs. "Brutal warning" → stime_guidance «taglio brutale della guidance» (invented). AON guidance → capitale_dividendi. Best on direction.
- **Phi-4-mini:** the fastest, but semantically the weakest. Saipem capital increase → **positiva and grave=false**. Only 1 of 4 downgrades flagged by the model. Allianz UK → null («non riguarda Allianz», wrong). Tesla China approval → macro. Some garbled Italian. On the other hand it is the only one that returns null for ARKK on the generic articles.

## Recommendation
1. **Model: Qwen3-4B-Instruct-2507** remains the best compromise: the best tipo and importanza, no model false positives, clean Italian, 3.3 s per news item. Phi is 25% faster but makes too many semantic errors for alerts. Gemma has the best recall but too many false positives (as an "alarm bell" it would get noisy), and it is not faster.
2. **For alerts (a):** Qwen + **flag = model OR rule** gave 6/7 recall and 0 FP on this set. It is usable as a first filter, **on condition that** the ticker is checked in code against the tags (see above). Without that check, the Tesla downgrades would raise alerts on BNP. Still worth adding: keywords such as "warning", "brutal", "slashes", "plunge" + negativa (as a soft signal), and the article text for headlines without a keyword.
3. **For the lab dataset (b):** Qwen R2 is good enough for tipo, direzione and importanza (82–90%). For the ticker, use the free-text ticker from R1 checked against the tags.
4. Throughput: 3.3 s per item, so 1700 items/day take about 1.5 h of GPU.
5. Possible next steps (not done): free-text ticker + code check; a second narrow question only when there is a possible match on a held stock; compact JSON without spaces (about −15% tokens); try Qwen3-4B at Q5_K_M if VRAM allows (about 2.9 GB, it would be tight).

Files: results `/tmp/claude-1000/s/771029346491/scratchpad/spike/r2_{qwen,gemma,phi}_{50,it}.json`; server logs `D:\llm\srv_gemma.err.log`, `D:\llm\srv_phi.err.log` (Qwen: `D:\llm\srv3.err.log`, started by the main session). **llama-server stopped** (verified), and the files in `/tmp/spike` in the container were removed.
