"""«Notizie lette da un modello locale» (spec 2026-12-08-notizie-modello-locale-design.md, approved by Matteo on
08/12): a small language model on the GPU of the Windows PC (Qwen3-4B behind llama-swap, connector `local_llm`)
classifies every collected news item every 15 minutes (`job`), grave news on the titles held on the real-money
portfolios reach Matteo on Telegram (`alerts`), and the classifications become the lab dataset
`notizie_classificate`. The model never decides anything about trading: it only informs. Everything is switched on
and off from the admin page «Elaborazioni GPU» (`settings`), off after deploy."""
