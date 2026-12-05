# Templates

Jinja2 templates rendered by `src/letsgau/build.py` (autoescaped).

| File | Page |
| --- | --- |
| `base.html` | layout: head with canonical/hreflang/Open Graph, sticky header, footer with AI notice, "last updated" with the link to the "recent changes" page, and the latest run of each job |
| `day.html` | day page: row of active filters, sorted event list, pager, and the filter panel (tag chips, grouping) opened by the Filter button in the date bar row (`partials/datebar.html`) |
| `partials/event.html` | macros for one event row (`<details>`, works without JavaScript) |
| `redirect.html` | `/`: jumps to the stored language (`localStorage`), else the default language |
| `page.html` | content pages from `instance/content/*.md` |
| `feedback.html` | feedback form (`site.feedback_form_endpoint`) or `mailto:` links, link to the issue forms |
| `changes.html` | "recent changes" (`/de/neu/`, `/en/new/`): new, cancelled and moved events per events run (`data/runs.json`), `noindex` |
| `not_found.html` | `/404.html`, served by GitHub Pages for every missing path: forwards to the start page in the path's language (absolute links, `noindex`) |

UI strings come from `i18n/<lang>.yaml`; event texts are bilingual in the data.
