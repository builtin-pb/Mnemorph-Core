# Searching and reading the Cryptology ePrint Archive

[eprint_mcp.py](eprint_mcp.py) is an MCP server that lets agents search and read the [Cryptology ePrint Archive](https://eprint.iacr.org). It uses only the Python standard library (3.9+) and, when installed, `pdftotext` from poppler. It needs no account, never submits anything and never downloads PDFs.

| Tool | What it does | Network use |
|---|---|---|
| `eprint_search` | Searches titles, authors and abstracts of every paper (1996 to today), with filters for author, category, years and posting or revision date, sorted by relevance, newest or latest revision. Without a query it lists papers, such as what is new this week. | None at query time: a local index, refreshed at most daily |
| `eprint_paper` | One paper's record from its page: authors with affiliations and ORCID, abstract, category, publication info (venue), keywords, history, license and BibTeX. | One page |
| `eprint_read` | Returns the text of a paper's PDF page by page from a copy the user saved, plus its local path so an agent can view figures and equations. | None |

## Why it works this way

ePrint's [robots.txt](https://eprint.iacr.org/robots.txt) bars automated agents from `/search`, PDFs and old versions, and its RSS feed holds only recent papers, so scraping search or filtering RSS cannot cover the archive. It offers all metadata under CC0 over OAI-PMH for harvesting, so the server harvests that once (about 60 requests, one second apart) into a SQLite full-text index and then fetches only changed records, at most once a day as ePrint asks. Paper pages are open to crawlers.

PDFs are different. ePrint serves them only to web browsers: scripted requests get a Cloudflare challenge (HTTP 403, `cf-mitigated: challenge`, checked December 4, 2026), and robots.txt disallows `*.pdf` for every user agent. The [IACR AI policy](https://iacr.org/policy/AIPolicy.html), section 4 (revised November 10, 2026), restricts wholesale AI crawling of full text posted before the policy, "permits users to direct their AI sessions to fetch individual publicly available articles that they wish to analyze" and says IACR keeps technical measures for that distinction. The server stays on the safe side of that line: `eprint_read` asks the user to save the PDF from a browser, takes the saved path once and then finds the copy by paper id, in any session. It warns when the file's first page does not match the paper's title or predates its latest revision. If the first pages carry the policy's "Do not upload to AI systems" notice, it returns no text and deletes its copy. Each paper's own license (usually CC BY) governs reuse, and results carry it for attribution.

## Install

```sh
claude mcp add --scope user eprint -- /usr/bin/python3 -I <framework root>/tools/eprint_mcp.py
/usr/bin/python3 -I <framework root>/tools/eprint_mcp.py sync
```

The second command builds the index in under two minutes; otherwise the first session's searches start it and report partial results until it finishes. Only sessions started afterwards get the tools. Remove the server with `claude mcp remove --scope user eprint` and its data with `rm -r ~/.local/state/eprint-mcp`. For text extraction install poppler (`brew install poppler`; Debian/Ubuntu `apt install poppler-utils`); without it `eprint_read` returns the PDF's path for the agent's own file reader.

An agent without MCP runs the same tools from the shell: `python3 tools/eprint_mcp.py eprint_search '{"query": "lattice signatures", "since": "2026-11-01"}'`. `python3 tools/eprint_mcp.py status` reports the index and saved PDFs.

## Data

`~/.local/state/eprint-mcp/` (or `EPRINT_MCP_STATE`) holds `index.sqlite3` (about 80 MB for 28,000 papers) and saved PDFs in `pdf/`. Concurrent sessions share them: a file lock lets one process harvest at a time, and an interrupted first harvest resumes from its OAI-PMH token while that is valid.

## Limits

- Bulk metadata lacks keywords, publication info and affiliations, so search cannot filter by venue or keyword; `eprint_paper` shows them for one paper.
- Withdrawn papers are absent from search: OAI-PMH sends them without metadata. `eprint_paper` still shows their pages, and earlier versions of any paper are unavailable because robots.txt bars `/archive/versions`.
- ePrint has no citation data; papers never posted to ePrint need other sources.
- Full text needs the user to save each PDF from a browser.
- `pdftotext` turns equations, tables and two-column layouts into rough text; the agent should view the pages that matter.
- Search is lexical with English stemming: `lattice` finds `lattices`, but `PIR` does not find `private information retrieval`.
- [The tests](tests/test_eprint_mcp.py) use synthetic OAI-PMH pages, a synthetic paper page and fake PDF text; they check harvesting, resumption, withdrawals, search, page parsing, saved-copy checks and the AI notice, not ePrint's live behaviour.
