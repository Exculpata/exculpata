#!/usr/bin/env python3
"""Synthetic manual entity journey in a disposable loopback app, without a model."""
from browser_acceptance.entity_review import review
from browser_acceptance.runtime import page_text as page_text

if __name__ == "__main__":
    review(discovery=False)
