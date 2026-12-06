"""Questions about things this data cannot show (core requirement: no
unsupported conclusions).

If the user's CURRENT message mentions one of these concepts, the loop:
  1. adds a Python scope notice to the model's messages (the fact travels in
     the data, not only in the system prompt);
  2. refuses ask_clarification for that turn (error UNSUPPORTED_REQUEST): the
     honest answer is "the data cannot show this", not "which stand-in measure
     do you want?" (H16 offered "zero sales" as a definition of "out of stock");
  3. prints the canonical "Not in this data" statement with the final answer,
     whatever the model wrote.

Detection is deliberately a short keyword list: an unknown phrasing is
missed (the prompt rules still apply), and a false hit only adds a true
statement to the answer and turns a clarifying question into an answer.
"""
from __future__ import annotations

import re
from typing import Dict, List

UNSUPPORTED: Dict[str, tuple] = {
    "STOCK_NOT_IN_DATA": (
        r"out[- ]of[- ]stock|stock[- ]?outs?|in[- ]stock|sold[- ]out|sells? out|selling out|inventory|"
        r"on[- ]hand|ran out|runs? out|running out|shortages?|backorders?|stock levels?",
        "Inventory, stock levels and product availability are not in this data. Zero or low orders do not "
        "show that a product was out of stock or sold out; this data cannot identify stockouts."),
    "PROFIT_NOT_IN_DATA": (
        r"profit|margins?\b|markup|net income",
        "Retailer profit, margins and retail revenue are not in this data. Procurement dollars are what "
        "retailers paid the state, not profit."),
    "CONSUMER_NOT_IN_DATA": (
        r"\bcustomers?\b|\bconsumers?\b|\bshoppers?\b|checkout|consumer demand",
        "Consumer purchases and demand are not in this data; it records state sales to licensed retailers "
        "(procurement)."),
    "STATEWIDE_NOT_IN_DATA": (
        r"statewide|state[- ]wide|whole state|all of iowa|iowa's total|market share",
        "Only 20 selected stores are included; statewide totals are not in this data."),
}


def detect(text: str) -> List[str]:
    low = text.lower()
    return [code for code, (rx, _) in UNSUPPORTED.items() if re.search(rx, low)]


def statement(code: str) -> str:
    return UNSUPPORTED[code][1]


def notice(codes: List[str]) -> str:
    return ("Python scope check: this question asks about something the data cannot show. "
            + " ".join(statement(c) for c in codes)
            + " Do not answer with a stand-in measure as if it answered the question, and do not ask the user "
              "to pick one. Call final_answer saying what is missing and what data would be needed. You may "
              "mention an answerable related question, labelled as a different question.")
