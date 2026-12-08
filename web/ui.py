"""Presentation components shared by the dashboard views."""
from datetime import datetime
import json
from numbers import Real
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.io as pio

BERLIN = ZoneInfo("Europe/Berlin")


def local_time(stamp, pattern="%d %b %Y, %H:%M %Z"):
    value = datetime.fromisoformat(stamp) if isinstance(stamp, str) else stamp
    return value.astimezone(BERLIN).strftime(pattern) if value else "—"


def number(value, digits=1):
    return "—" if pd.isna(value) else f"{value:,.{digits}f}"


def panel(title, *items, note="", anchor=None):
    return {"kind": "panel", "title": title, "items": items, "note": note, "anchor": anchor}


def details(title, *items, expanded=False):
    return {"kind": "details", "title": title, "items": items, "expanded": expanded}


def columns(*items):
    return {"kind": "columns", "items": items}


def note(text, tone="muted"):
    return {"kind": "note", "text": text, "tone": tone}


def code(text):
    return {"kind": "code", "text": text}


def source(label, url):
    if isinstance(url, str):
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.netloc in ("www.espn.com", "site.api.espn.com"):
            return {"kind": "source", "label": label, "url": url}
    return None


def metrics(*cards):
    return {"kind": "metrics", "cards": cards}


def card(label, value, context=""):
    return {"label": label, "value": value, "context": context}


def chart(figure, height=340, *, label=None):
    figure.update_layout(
        template="plotly_dark", height=height, autosize=True,
        colorway=["#8fe0aa", "#edba71", "#9aa9ef", "#f38f87", "#93c5d3", "#d0a6de"],
        font={"family": "system-ui, sans-serif", "color": "#c0cec7", "size": 12},
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        margin={"l": 22, "r": 18, "t": 48 if figure.layout.title.text else 20, "b": 45},
        legend={"orientation": "h", "x": 0, "y": -0.22},
    )
    figure.update_xaxes(gridcolor="#273a33", linecolor="#273a33", automargin=True)
    figure.update_yaxes(gridcolor="#273a33", linecolor="#273a33", automargin=True)
    return {"kind": "chart", "spec": json.loads(pio.to_json(figure)),
            "label": label or figure.layout.title.text or "Interactive chart"}


def _cell(value, percent):
    if isinstance(value, (list, tuple, dict)):
        return str(value), None
    if pd.isna(value):
        return "—", None
    if isinstance(value, bool):
        return ("Yes" if value else "No"), int(value)
    if isinstance(value, Real):
        if percent:
            return f"{value:.1%}", float(value)
        return (f"{value:,}" if isinstance(value, int) else f"{value:,.2f}".rstrip("0").rstrip(".")), float(value)
    return str(value), None


def table(rows, *, percents=(), search=False, empty="No entries for this view."):
    frame = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
    names = [str(column) for column in frame.columns]
    return {"kind": "table", "headings": [name.replace("_", " ").capitalize() if "_" in name else name
                                        for name in names],
            "rows": [tuple(_cell(value, name in percents) for name, value in zip(names, row))
                     for row in frame.itertuples(index=False, name=None)],
            "search": search, "empty": empty}


def select(query, key, label, options, default=None, *, search=False):
    choices = ([(str(value), name) for value, name in options.items()] if isinstance(options, dict)
               else [(str(value), str(value)) for value in options])
    allowed = {value for value, _ in choices}
    fallback = str(default) if default is not None else (choices[0][0] if choices else "")
    value = query.get(key, fallback)
    return {"key": key, "label": label, "choices": choices, "search": search,
            "value": value if value in allowed else fallback}


def filters(query, *fields, anchor=None, auto=True):
    keys = {field["key"] for field in fields}
    return {"kind": "filters", "fields": fields, "anchor": anchor, "auto": auto,
            "hidden": [(key, value) for key, value in query.items(multi=True) if key not in keys]}
