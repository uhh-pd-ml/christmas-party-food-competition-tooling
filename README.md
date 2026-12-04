# Christmas party food competition

These scripts turn a Google Forms registration export into a StrawPoll vote and
printable A4 tent cards with per-dish voting QR codes.

## Create or update the poll

Use Python 3.9 or later and export the complete registration CSV with its
original column headers and row order. The script includes attendees with a
dish name and skips blank names and a single `-` after trimming whitespace.

```sh
export STRAWPOLL_API_KEY='your-api-key'
python3 food_poll.py registrations.csv --dry-run
python3 food_poll.py registrations.csv
```

Keep `food_poll_state.json` for subsequent runs and use a complete export in the
same row order, since dish IDs come from CSV row numbers. The sync only adds
poll options. If an earlier run published a `-` entry, it stays on StrawPoll
and is omitted from the regenerated `food_poll_links.csv`.

## Print the tent cards

Generate the LaTeX file from `food_poll_links.csv`, then compile it twice with
LuaLaTeX. The LaTeX installation needs the `geometry`, `fontspec`, `tikz`,
`qrcode`, and `adjustbox` packages.

```sh
python3 food_standees.py
lualatex food_standees.tex
lualatex food_standees.tex
```

Print `food_standees.pdf` on A4 at actual size, cut along the solid lines, and
fold along the dashed lines. Use `food_standees.py --help` for options to print
only selected dishes.
