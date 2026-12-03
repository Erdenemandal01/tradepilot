"""The free, keyless "official" economic calendar (TRADEPILOT_CALENDAR_PROVIDER=official).

Four public sources, each read by its own small parser: the BEA release
schedule (``bea``, an ICS file), the Federal Reserve Board calendar
(``fedboard``, JSON), the New York Fed's monthly Economic Indicators Calendar
(``nyfed``, an HTML page) and the Forex Factory weekly export (``forexfactory``,
JSON; its data is used only inside TradePilot's own filter and never copied
into the repo). ``common`` holds what they share: the table of event kinds
the filter knows, the title matching, New York time and the capped HTTP
getter. ``provider`` combines them behind ``base.CalendarProvider``.

Nothing is imported here on purpose: the package is loaded only when the
provider is chosen.
"""
