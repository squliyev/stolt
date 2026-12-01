# SciLifeLab Data Repository: Figshare API reference

Base URL `https://api.figshare.com/v2`. Public, no login, JSON. The SciLifeLab Data
Repository (portal <https://figshare.scilifelab.se>) is Figshare **institution 803**: the
main group 26201 plus dozens of facility/project subgroups (27020 NBIS, 27041, 36135, 52950,
…). Most DOIs start `10.17044/scilifelab.`; some older items have `10.17044/NBIS/…`,
`10.5879/BILS/…` or `10.6084/m9.figshare.…` DOIs, or none.
API behaviour below was checked against the live API on 2026-12-01; numbers are marked as
snapshots and will drift.

## Scope (how 803 was found)

- OAI-PMH `GET /oai?verb=GetRecord&metadataPrefix=oai_dc&identifier=oai:figshare.com:article/35142250`
  lists `<setSpec>portal_803</setSpec>`.
- `GET /articles?institution=803&page_size=1000` → only items whose `url_public_html` is on
  `figshare.scilifelab.se`, from many groups; `POST /articles/search` accepts
  `"institution": 803` the same way. Evidence (snapshot 2026-12-01): the institution listing
  has 581 rows, all on figshare.scilifelab.se; `GET /articles?page_size=1000` without it is a
  full page of 1000 with 1 SciLifeLab item. Search `protein`: 1000+ hits without the filter
  (mostly frontiersin/plos/acs.figshare.com), 123 with it, all on figshare.scilifelab.se.
- Item JSON has no institution field: to check one item, test that `url_public_html` is on
  `figshare.scilifelab.se` (`group_id` is often a subgroup, so `== 26201` is wrong).
- Snapshot 2026-12-01: 581 items in 67 groups (group 26201: 260). dataset 345,
  presentation 109, educational resource 41, online resource 22, figure 15, software 14,
  poster 13, journal contribution 12, media 5, workflow 4, conference contribution 1.

## Routes

| Route | Returns |
|---|---|
| `GET /articles?institution=803&page_size=N&page=P` | Item summaries (all groups). Add `&order=published_date&order_direction=desc` for newest first |
| `POST /articles/search` | Item summaries matching `search_for` (body below) |
| `GET /articles/{id}` | Full metadata of the **latest** version, incl. `files` |
| `GET /articles/{id}/versions` | `[{version, url}]` |
| `GET /articles/{id}/versions/{N}` | Full metadata of version N (its own licence, DOI, files) |
| `GET /articles/{id}/files?page_size=1000&page=P` | Files of the latest version. **Default page size is 10** |

- `page_size` maximum is 1000 (`1001` → HTTP 400 "page_size: 1001 is greater than the
  maximum of 1000"). Page until a page has fewer than 1000 rows (search too: `"page": P`).
- Unknown id or version → HTTP 404 `{"message": "Entity not found: ...", "code": "EntityNotFound"}`.
- Too many requests in a short time → HTTP 403 with an HTML body (nginx). The block is
  per client and lifts after a few minutes. Seen after ~250 sequential item fetches.
  The MCP client caches responses in memory for 10 minutes (one fetch per URL even for
  parallel calls) to stay under this. It times out after 15 s per attempt, 25 s overall;
  list_versions fetches at most the newest 10 versions + v1 within 45 s.

### Search body

```json
{"search_for": "ancient DNA", "institution": 803, "page_size": 1000, "page": 1}
```

Without `"institution"` the search runs over all of Figshare (e.g. `protein` returns
Frontiers supplements from groups 11854 / 11929). `"group": 26201` misses the subgroups
(snapshot 2026-12-01, group vs institution): `TP53` → 0 vs 2 (AML datasets 21557163,
23715648); `:title: protein` → 14 vs 26; `cancer` → 38 vs 86; `protein` → 62 vs 123.

## Search syntax (behaviour verified 2026-12-01)

Hit counts are a snapshot (2026-12-01) in group 26201 unless marked "803"; they show the
behaviour and will drift.

| Query | Hits | Meaning |
|---|---|---|
| `protein` | 62 | Free text over title, description, keywords, categories, authors |
| `cancer` / `plasma` | 38 / 18 | |
| `cancer plasma` | 7 | Space = AND |
| `cancer and plasma` | 7 | Lower-case `and` is ignored (same as above) |
| `cancer OR plasma` | 47 | `OR` works |
| `cancer AND plasma` | 100+ | **Broken**: upper-case `AND` returns loosely related items. Don't use |
| `cancer NOT plasma` | 48 | **Broken**: more hits than `cancer`; NOT is not honoured |
| `single cell` vs `"single cell"` | 20 vs 13 | Quoted phrase works in free text |
| `proteom`, `proteom*`, `proteomics` | 40, 40, 43 | Matching is stemmed/loose; `*` adds nothing |
| `:title: protein` | 14 (803: 26) | Title only (single word: leave it unquoted) |
| `:title: "protein"` | 0 | A quoted value after `:title:` must equal the whole title |
| `:title: single cell` | 23 | Several unquoted words after a selector = ANY word (OR-like) |
| `:title: "single cell"` | 0 | Quoted phrase after `:title:` only matches a **whole** title |
| `:title: "metaJAM Resources"` | 1 | (whole title: works) |
| `:description: protein` | 56 | Description only |
| `:author: Lundberg` | 5 | Author name |
| `:author: Emma Lundberg` | 14 | **Wrong**: any author named Emma *or* Lundberg (e.g. Emma Torell) |
| `:author: "Emma Lundberg"` | 2 (803: 3) | Correct: 14315777, 26116974 (+ 18118022 in a subgroup). Quote full names |
| `:keyword: proteomics` | 8 | The item's keywords (`tags` in the response) |
| `:keyword: "ancient DNA"` | 2 | Quoted phrase works |
| `:category: Proteomics` | 27 | Category title |
| `:category: "Cancer diagnosis"` | 7 | Quoted phrase works |
| `:description: "single cell"` | 14 | Quoted phrase works |
| `:doi: 10.17044/scilifelab.35038009` | 1 | |
| `:resource_title: metaJAM` | 1 | Linked resource title |
| `:tag: proteomics` | error | HTTP 400 `unknown selector`; use `:keyword:` |
| `:author: "Lundberg" OR :author: "Uhlén"` | 8 | OR between field filters works |
| `:title: metaJAM OR :title: Anthophora` | 3 (803: 3) | |
| `MS` | error | HTTP 422 `Expected length to be at least 3 characters` |
| `:title:` (selector only) | error | HTTP 500 |
| `TP53` | 0 (803: 2) | Subgroup AML datasets (see above). Metadata only, not file contents |
| `:doi: 10.17044/NBIS/G000003` | 803: 1 | Finds items with non-`scilifelab.` DOIs (12058221 SweGen) |
| `1:2:3` | (hits) | Not a selector: a selector is `:word:` at the start of a token |

Search can also return **unpublished** items with no `publishedDate` (formerly
`published_date`, e.g. 34735341, "Early Epigenetic Biomarkers…");
`GET /articles/34735341` is 404. Drop them. The
`/articles?institution=803` listing does not include them.

## Item summary fields (list and search)

`id, title, doi (with .vN of the latest version), defined_type_name, group_id,
publishedDate, url_public_html, url_public_api, resource_title, resource_doi`.
`publishedDate` (formerly `published_date`) is the **latest version's** date (28351367: 2026-04-10, v3; v1 was
published 2025-06-11). The first publication date is in the item's `timeline.firstOnline`
(28351367: 2025-06-11; 14869077, v11: 2021-08-05) or `/versions/1`. Single-version items
have only `timeline.posted`.
No licence or size: fetch the item for those.

`defined_type_name` counts: see Scope above.

## Item fields (`/articles/{id}` and `/versions/{N}`)

```
id, title (may contain HTML), doi, version, group_id (26201 or a subgroup), defined_type_name
publishedDate (formerly published_date), modified_date, url_public_html (must be on figshare.scilifelab.se), citation
timeline {posted, firstOnline}         firstOnline = first version's date (multi-version items)
license {name, url}                     differs per item and version
authors[] {full_name, orcid_id}
tags[] (= keywords), keywords[], categories[] {title}
description                             HTML; strip tags
funding_list[] {title}, references[], resource_title / resource_doi (linked paper or code)
size                                    total bytes, also set when files are hidden
files[] {id, name, size, download_url, computed_md5, supplied_md5, mimetype, is_link_only}
is_embargoed, embargo_type ("file"), embargo_date, embargo_reason
is_metadata_record, metadata_reason     data not in the repository ("files" empty or absent)
```

Licences seen (snapshot 2026-12-01, group 26201's 260 items): CC BY 4.0 (197), Restricted
Access (38, <https://www.scilifelab.se/data/restricted-access/>), CC BY-NC-ND 4.0 (8),
CC BY-NC-SA 4.0 (6), MIT (4), CC0 (3), CC BY-NC 4.0, CC BY-SA 4.0, Apache 2.0, GPL 3.0+ (1 each).

## Examples (live 2026-12-01)

- **Versioned DOI.** `10.17044/scilifelab.28351367.v1` → `/articles/28351367/versions/1`:
  licence *Restricted Access*. Versions 1, 2, 3 exist; v3 (2026-04-10) is *CC BY-NC-SA 4.0*.
  `/articles/28351367` always returns v3.
- **Largest file.** `/articles/35038009/files?page_size=1000` (metaJAM Resources): 5 files,
  810,293,251,459 bytes. Largest `gtdb_226.tar.gz`, 402,986,032,119 bytes (403.0 GB). The
  API lists `taxadb_nucl.sqlite` (73.5 GB) first, so don't take the first file.
- **Embargo.** 32626056 (Plasma Proteome Profiling of Ovarian Tumors): `is_embargoed`
  true, `embargo_date` 2027-08-20, no files listed, but `size` 5.7 GB.
- **Metadata-only.** 28342484 (RNA-Seq data from Ovarian Tumours): `is_metadata_record`
  true, reason "Because our data is sensitive.", licence Restricted Access, no files.
- **Subgroup items.** 35142250 (*Furcellaria lumbricalis* population genomics, group 52950),
  14869077 (SBDI Sativa curated 16S GTDB database, group 36135, v11), 29666605 (Arthropod
  Kraken2 Database v1, group 46773): all on figshare.scilifelab.se, all in scope.
- **Out of scope.** 35169940 has `group_id` 11929, DOI `10.3389/fmed...` and its page on
  frontiersin.figshare.com: not SciLifeLab.

### Python: complete file list, largest first

```bash
python3 - <<'EOF'
import json, urllib.request
A = "https://api.figshare.com/v2"
get = lambda u: json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "stolt-agent-toolkit/0.1"}), timeout=30))
item = get(f"{A}/articles/35038009")
assert item["url_public_html"].startswith("https://figshare.scilifelab.se/")
files, page = [], 1
while True:
    chunk = get(f"{A}/articles/35038009/files?page_size=1000&page={page}")
    files += chunk
    if len(chunk) < 1000: break
    page += 1
for f in sorted(files, key=lambda f: -f["size"]):
    print(f"{f['size'] / 1e9:8.1f} GB  {f['name']}")
EOF
```
