---
name: data-repository
description: Find and describe research data in the SciLifeLab Data Repository (figshare.scilifelab.se, Figshare institution 803, DOIs 10.17044/scilifelab.*). Use when asked whether SciLifeLab or Swedish life-science research has published a dataset on a topic, for a dataset's DOI, licence, authors, citation, versions, embargo/restricted-access status, file list or file sizes, for datasets by an author, or for the newest items in the SciLifeLab repository. Metadata only; never downloads data files.
---

# SciLifeLab Data Repository (Figshare)

SciLifeLab's data repository, <https://figshare.scilifelab.se>, runs on Figshare. It holds
public datasets, plus presentations, educational resources, software, posters, … from Swedish
life-science research. The Figshare API is public JSON and needs no login. The repository is
**Figshare institution 803**: a main group (26201) plus dozens of facility and project
subgroups (e.g. 27020, 36135, 52950). Most DOIs are `10.17044/scilifelab.<id>.v<N>`; some
older items have NBIS/BILS (`10.17044/NBIS/…`) or `10.6084/m9.figshare.…` DOIs.

## Calling the API

Base URL `https://api.figshare.com/v2`. Use `curl -s` or any HTTP tool. Send a
`User-Agent` and keep calls few and sequential: Figshare answers bursts with HTTP 403.

| Goal | Call |
|---|---|
| Search metadata | `POST /articles/search` JSON `{"search_for": "...", "institution": 803, "page_size": 1000}` |
| Newest items | `GET /articles?institution=803&page_size=10&order=published_date&order_direction=desc` |
| Every item (count, by type) | `GET /articles?institution=803&page_size=1000&page=1` (then page 2, … until < 1000 rows) |
| One item (latest version) | `GET /articles/{id}` |
| One pinned version (`.vN` DOI) | `GET /articles/{id}/versions/{N}` |
| All versions | `GET /articles/{id}/versions` |
| Files (latest version) | `GET /articles/{id}/files?page_size=1000` (default page size is only 10) |

```bash
curl -s -A "stolt-agent-toolkit/0.1" -X POST https://api.figshare.com/v2/articles/search \
  -H 'Content-Type: application/json' \
  -d '{"search_for": "ancient DNA", "institution": 803, "page_size": 1000}' | python3 -c '
import json, sys
for a in json.load(sys.stdin):
    if a.get("publishedDate") or a.get("published_date"):  # unpublished items have no public page
        print(a["id"], a["defined_type_name"], a["doi"], a["title"])'

curl -s -A "stolt-agent-toolkit/0.1" https://api.figshare.com/v2/articles/35038009 | python3 -c '
import json, sys
d = json.load(sys.stdin)
assert d["url_public_html"].startswith("https://figshare.scilifelab.se/"), "not a SciLifeLab item"
print(d["title"], d["doi"], "v%s" % d["version"], d["license"]["name"], d["size"], "bytes")
for f in sorted(d.get("files", []), key=lambda f: -f["size"]): print(f["name"], f["size"])'
```

Search syntax that works, response fields and more examples:
[references/api.md](references/api.md).

**Network:** you need `api.figshare.com`. In a sandbox with an egress allowlist, it must be
allowed. If calls fail with a proxy error or 403, tell the user; don't guess.

## Pitfalls (read before answering)

1. **Search covers metadata, not data.** Titles, descriptions, keywords, categories and
   authors are searched; file contents are not. No hit means "no item mentions it", not
   "no data on it". Try synonyms and broader terms, and say which terms you searched.
2. **Scope = institution 803, not group 26201.** Pass `"institution": 803`; plain Figshare
   search returns millions of unrelated items, and `"group": 26201` misses every subgroup
   (e.g. `TP53` finds nothing in group 26201 but AML datasets in subgroups).
   For an item fetched by id, check that `url_public_html` is on `figshare.scilifelab.se`
   (`group_id` is often a subgroup; 35169940 is a Frontiers supplement on frontiersin.figshare.com).
3. **Not every item is a dataset.** Check `defined_type_name` (dataset, presentation,
   software, …). Filter by type *before* taking the top N, and say "items" unless filtered.
4. **Licences differ per item and per version.** Report the licence every time.
   `Restricted Access` means access on request, not open data.
   10.17044/scilifelab.28351367.v1 is Restricted Access; its v3 is CC BY-NC-SA 4.0.
5. **Versions.** A DOI ending in `.vN` is that version: fetch `/articles/{id}/versions/{N}`,
   not `/articles/{id}` (always the latest). Name the version you report.
   `publishedDate` (formerly `published_date`, in search, lists and items) is the **latest
   version's** date: 28351367
   shows 2026-04-10 (v3) but was first published 2025-06-11 (v1). For "when was it first
   published", use `timeline.firstOnline` of the item (2025-06-11 for 28351367; absent for
   single-version items, use `timeline.posted`) or the v1 date from `/versions`.
6. **Files can be huge** (metaJAM Resources: 5 files, 810 GB). Report sizes and links;
   never download. Get the complete list (`page_size=1000`): the default `/files` page is
   10 files and is not sorted by size. Sizes are bytes; we print decimal units (1 GB = 10⁹ B).
7. **Hidden files.** `is_embargoed` (files hidden until `embargo_date`) and
   `is_metadata_record` (data held elsewhere, often sensitive human data) items have no
   public files even when `size` is non-zero. Say so.
8. **HTML.** `description` and some titles contain HTML (`<b>`, `<i>`, `<p>`); strip it.
9. **Search operators.** Space-separated words are ANDed. `OR` and `"quoted phrases"` work.
   `AND` and `NOT` do **not** work (`cancer AND plasma` returns many loosely related items,
   far more than `cancer plasma`). Selectors `:title:`, `:author:`, `:keyword:`, `:category:`,
   `:description:` work, but several **unquoted** words after a selector match ANY of them:
   `:author: Emma Lundberg` also finds "Emma Torell"; `:author: "Emma Lundberg"` finds only
   her items. Quote multi-word values, except after `:title:`: there a quoted value only
   matches a whole title (`:title: "protein"` → 0 hits), so give single title words unquoted
   (`:title: protein`, `:title: metaJAM OR :title: Anthophora`) and for a title phrase search
   the words and check titles yourself. `:tag:` is an error (use `:keyword:`). Per field, OR
   works between quoted values: `:author: "Lundberg" OR :author: "Uhlén"`. A query of fewer
   than 3 characters (`MS`) → HTTP 422, and a selector alone (`:title:`) → HTTP 500. The MCP
   tools drop `NOT term` (with a note) and reject these queries; filter exclusions yourself.
10. **Unpublished items.** Search can return items with no `publishedDate` (formerly
    `published_date`, e.g. 34735341); their pages are 404. Drop them.
11. **Be gentle.** Figshare blocks a client for a few minutes after a few hundred quick
    requests. Don't loop over every item, or over every version of a many-version item
    (14869077 has 11).

## Steps

- **"Is there data on X?"** search (try 2–3 phrasings) → filter `defined_type_name` →
  `GET /articles/{id}` for the top hits → report title, DOI, type, licence, size.
- **"Tell me about DOI …"** parse id and `.vN` → fetch that version → check the host →
  licence, authors, citation, embargo / metadata-only status, latest version.
- **"Which files / how big?"** `/files?page_size=1000` (or the version's `files`) → sort
  by `size` → give names, sizes, total and links.
- **"Datasets by person P"** search `:author: "Given Surname"` (quoted) → confirm the
  author list with `GET /articles/{id}`; a surname alone also finds namesakes.
- **"How many datasets?"** list `?institution=803` (all pages) and count `defined_type_name`;
  give the date, as the count grows.

## Answer format

> **metaJAM Resources** (dataset), DOI [10.17044/scilifelab.35038009.v1](https://doi.org/10.17044/scilifelab.35038009.v1), version 1, published 2026-11-26
> - Authors: Ernst Johnson, Chenyu Jin, Jamie Alumbaugh, Benjamin Guinet, Nathan Martin
> - Licence: CC BY 4.0
> - Files: 5, 810.3 GB in total; largest `gtdb_226.tar.gz` (403.0 GB). Not downloaded.
>
> One or two sentences on what the data are, from the description.
>
> *Source: SciLifeLab Data Repository (figshare.scilifelab.se), Figshare API
> `GET /v2/articles/35038009`, retrieved 2026-12-01. Searched metadata for "ancient DNA".*
