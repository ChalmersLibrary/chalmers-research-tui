"""Gör att programmet kan startas med `python -m research_tui`, även när pip:s Scripts-mapp inte finns i PATH."""
from .app import main

main()
