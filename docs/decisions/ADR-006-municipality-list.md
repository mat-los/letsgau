# ADR-006: A list of municipalities instead of a drive-time area

- Status: accepted
- Date: 2026-11-13 (recorded 2026-12-05)
- Supersedes: [ADR-002](ADR-002-openrouteservice-heigit-host.md) (OpenRouteService part)

## Context

The concept defined the region as a drive-time isochrone around a centre
(OpenRouteService, 30 minutes around Schongau). In practice the isochrone cut
municipalities in half, its edge changed with the road network, the place list
needed an API key, and "within 30 minutes" was hard to explain to
visitors and organisers ("is Peiting in or not?").

## Decision

- The region is `region.municipalities`: a list of municipalities by name
  and/or postcode. Districts are found automatically; `separate` lists
  districts that are shown as a place of their own (e.g. Herzogsägmühle).
- The geo stage reads each municipality's places from OpenStreetMap with one
  Overpass query each (postcode area, else the `admin_level=8` boundary). No
  key is needed; the Overpass fallback list of ADR-002 stays.
- The fingerprint is the hash of the municipality list; a change recomputes
  the places and forces discovery. The event crawl batches by municipality.
- The coverage line on the site names the municipalities ("Events in
  Schongau, Altenstadt, Peiting und Hohenfurch").

## Consequences

- No OpenRouteService key or calls; `ORS_*` settings and `geo/isochrone.geojson`
  are gone (an old copy may remain on the `data` branch).
- `places.json` files of the drive-time era still load: their extra fields are
  optional and ignored, and the next geo run rewrites the file.
- Grouping "by place" on the site sorts by place name instead of drive time.
