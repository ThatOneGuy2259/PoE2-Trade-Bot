"""Market core: GGG currency-exchange feed -> hourly bars -> signals + arbitrage.

Discord-free and web-free on purpose: the portal and the bot are both thin consumers of
`MarketService` (service.py).
"""
