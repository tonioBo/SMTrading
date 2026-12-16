"""«Giri semplici» (E19 + E20, owner 15-16/12/2026): the Risk Manager's and the Portfolio
Manager's scheduled runs start only when there is something to decide (`controllo`, no model),
fired by SMTrading (`job`) instead of Paperclip's schedule triggers; and the «fotografia del
giro» (`fotografia`, the MCP tool get_snapshot)."""
