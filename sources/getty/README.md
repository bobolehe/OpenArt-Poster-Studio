# Getty Open Content collector

This source uses the official Getty Museum Collection Linked Art API, SPARQL endpoint, image-media records, and IIIF Image API.

## Rights gate

An object enters the download queue only when **the selected image media record itself** contains both:

1. `http(s)://creativecommons.org/publicdomain/zero/1.0/`
2. `https://data.getty.edu/local/thesaurus/clearance/download`

The CC0 statement attached to an object/metadata record is not treated as image permission. This prevents metadata licensing from being confused with the rights of a particular image.

## Automatic coverage and updates

- `auto` walks every current `HumanMadeObject` that has Getty image media by keyset-paginating the official SPARQL endpoint. No category, artist, or date parameters are required.
- Every object is checked locally against poster-suitable flat-art classifications; physical objects remain in the audit database as ineligible records.
- Object and media responses are cached for seven days. Re-running `auto` refreshes expired records, discovers new records, and marks records missing from a completed full scan inactive.
- Interrupted runs keep their SQLite queue and upstream cache; the next run resumes without redownloading completed images.
- Getty also publishes an ActivityStream endpoint in `config.json` for future fine-grained change processing; the current implementation deliberately performs a full current-ID scan so deletions and classification/right changes are covered.

## Commands

```powershell
python run.py trial --max-records 100 --max-items 4
python run.py auto
python run.py export
```

Official references:

- <https://data.getty.edu/museum/collection/docs/>
- <https://www.getty.edu/projects/open-content-program/>
- <https://www.getty.edu/projects/open-content-program/faqs/>
