# Searching and reading the Cryptology ePrint Archive

[eprint_mcp.py](eprint_mcp.py) is an MCP server that lets agents search and read the [Cryptology ePrint Archive](https://eprint.iacr.org). It uses only the Python standard library (3.9+) and, when installed, `pdftotext` from poppler. It needs no account, never submits anything and never fetches PDFs from ePrint.

| Tool | What it does | Network use |
|---|---|---|
| `eprint_search` | Searches titles, authors and abstracts of every paper (1996 to today), with filters for author, category, years and posting or revision date, sorted by relevance, newest or latest revision. Without a query it lists papers, such as this week's. With `full_text`, searches the PDFs through the mirror: ranked papers with their best page, or every page holding the words, in one paper or all. | None: a local index, refreshed at most daily. `full_text`: one mirror request |
| `eprint_paper` | One paper's record from its page: authors with affiliations and ORCID, abstract, category, publication info (venue), keywords, history, license and BibTeX. | One page |
| `eprint_read` | Page-by-page text of a PDF from a given path, the cache, a newer `~/Downloads/YYYY-NNN.pdf` or the Open Cryptology mirror, plus its local path for figures and equations. | One PDF from the mirror per uncached paper |

## Why it works this way

ePrint's [robots.txt](https://eprint.iacr.org/robots.txt) bars automated agents from `/search`, PDFs and old versions, and its RSS feed holds only recent papers, so scraping search or filtering RSS cannot cover the archive. It offers all metadata under CC0 over OAI-PMH for harvesting, so the server harvests that once (about 60 requests, one second apart) into a SQLite full-text index and then fetches only changed records, at most once a day as ePrint asks. Paper pages are open to crawlers.

Even a scripted request for one PDF can receive a Cloudflare challenge (HTTP 403, `cf-mitigated: challenge`). The ePrint robots.txt disallows `*.pdf` for every user agent. Section 4 of the IACR AI policy restricts wholesale AI crawling of full text posted before the policy, “permits users to direct their AI sessions to fetch individual publicly available articles that they wish to analyze” and says IACR keeps technical measures for that distinction. [IACR AI policy](https://iacr.org/policy/AIPolicy.html)

[Open Cryptology](https://opencryptology.org/eprint), an unofficial, non-commercial mirror not affiliated with the IACR, holds PDFs of nearly every paper (28,974 of 28,981 on December 12, 2026); its [llms.txt](https://opencryptology.org/llms.txt) welcomes agents fetching individual papers but not bulk PDF downloads. Without a saved copy, `eprint_read` fetches that one PDF from `opencryptology.org/YYYY/NNN.pdf` and caches it, dated by the mirror's capture date. The result names the mirror, asks for the ePrint entry to be cited and notes withdrawal.

The mirror may lack a very recent paper or hold an older revision. Then save the PDF from ePrint in a browser under the full paper ID (for `2022/678`, `~/Downloads/2022-678.pdf`) and read `2022/678` again: a download newer than the cached copy replaces it. For another filename or folder, pass the path as `file`. It warns about a title mismatch or a copy older than the latest revision. If the first pages carry the policy's “Do not upload to AI systems” notice, it returns no text and removes its cached copy. Results include the paper’s license for attribution.

## Install

```sh
claude mcp add --scope user eprint -- /usr/bin/python3 -I <framework root>/tools/eprint_mcp.py
/usr/bin/python3 -I <framework root>/tools/eprint_mcp.py sync
```

The second command builds the index in under two minutes; otherwise the first session's searches start it and report partial results until it finishes. Only sessions started afterwards get the tools. Remove the server with `claude mcp remove --scope user eprint` and its data with `rm -r ~/.local/state/eprint-mcp`. For text extraction install poppler (`brew install poppler`; Debian/Ubuntu `apt install poppler-utils`); without it `eprint_read` returns the PDF's path for the agent's own file reader.

An agent without MCP runs the same tools from the shell: `python3 tools/eprint_mcp.py eprint_search '{"query": "lattice signatures", "since": "2026-11-01"}'`. `python3 tools/eprint_mcp.py status` reports the index and cached PDFs.

## Data

`~/.local/state/eprint-mcp/` (or `EPRINT_MCP_STATE`) holds `index.sqlite3` (about 80 MB for 28,000 papers) and cached PDFs in `pdf/`, whether saved by the user or fetched from the mirror. Concurrent sessions share them: a file lock lets one process harvest at a time, and an interrupted first harvest resumes from its OAI-PMH token while that is valid.

## Limits

- Bulk metadata lacks keywords, publication info and affiliations, so search cannot filter by venue or keyword; `eprint_paper` shows them for one paper.
- Withdrawn papers are absent from search: OAI-PMH sends them without metadata. `eprint_paper` still shows their pages, and earlier versions of any paper are unavailable because robots.txt bars `/archive/versions`.
- ePrint has no citation data; papers never posted to ePrint need other sources.
- Without a saved copy, full text depends on the unofficial mirror, whose copy may predate ePrint's latest revision.
- `pdftotext` turns equations, tables and two-column layouts into rough text; the agent should view the pages that matter.
- Local search is lexical with stemming: `lattice` finds `lattices`, but `PIR` does not find `private information retrieval`; `full_text` also matches body text and, for four or more words, meaning.
- [The tests](tests/test_eprint_mcp.py) use synthetic OAI-PMH pages, a synthetic paper page, fake PDF text and a fake mirror; they check harvesting, resumption, withdrawals, search, full-text requests, page parsing, mirror fetching and caching, saved-copy checks and the AI notice, not ePrint's or the mirror's live behaviour.
