# Evidence package format

For people and tools outside the platform that need to check an exported evidence package
without importing `cyberrange`. The reference implementation is
`src/cyberrange/evidence/package.py`; `tests/runs/test_t36_evidence_format.py` keeps this
document and the code in step (the field tables below are compared with the models, and the
verifier below is executed against real packages).

## Layout

A package is a directory, or the same tree as a zip archive (the `evidence/export` route and
`scenario run` both produce one):

```text
package.json            the envelope: {"manifest": {...}, "digest": "sha256:..."}
artifacts/<name>        one file per manifest entry, byte for byte as stored
```

Nothing else may be present: a file in `artifacts/` that the manifest does not list is a
verification failure (`unexpected:<name>`), as is a listed file that is missing
(`missing:<name>`) or whose bytes differ (`altered:<name>`).

The envelope has two keys:

| Field | Meaning |
|---|---|
| `manifest` | The package manifest, described next. |
| `digest` | `sha256:<hex>`, the hash that commits to the manifest (see "The digest rule"). |

## Package manifest fields

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer, always `1` | Format version. |
| `package_id` | string | The package's ID. |
| `run_id` | string | The run the evidence belongs to. |
| `tenant` | string | Owning tenant. |
| `correlation_id` | string | The run's correlation ID, shared with its audit events. |
| `reservation_id` | string or `null` | The reservation the run used. |
| `created_at` | string | UTC timestamp, written as `YYYY-MM-DDTHH:MM:SSZ`. |
| `overall_validity` | string or `null` | The run's evidence validity: `valid`, `partial`, `invalid` or `failed`. There is no pass or fail. |
| `entries` | array of entries | Every artifact, sorted by `name`, names unique. At least one. |
| `refused_by_store` | array of strings | Names of entries the evidence store refused while the run was live. Present only when non-empty. |

## Entry fields

| Field | Type | Meaning |
|---|---|---|
| `name` | string | File name under `artifacts/`; matches `^[A-Za-z0-9][A-Za-z0-9_.-]{0,126}$` (no slash). |
| `kind` | string | What the artifact is, for example `run_manifest`, `scorecard`, `ground_truth`. |
| `content_hash` | string | `sha256:<hex>` of the artifact's bytes. |
| `size_bytes` | integer | Length of the artifact in bytes. |
| `restricted` | boolean | The artifact is access-restricted in the store. |
| `source` | string or `null` | The collector that produced it. |

## The digest rule

`digest` is the SHA-256 of the manifest's canonical JSON, written `sha256:<hex>`:

1. Take every field of the manifest object, and every field of each entry, including those
   whose value is `null` or `false`.
2. Write `created_at` with microseconds: `YYYY-MM-DDTHH:MM:SS.ffffffZ` (for example
   `2026-01-01T00:00:00.000000Z`). The `package.json` spelling drops a zero fraction (and keeps
   a non-zero one), so a verifier that hashes the file's text unchanged gets the wrong digest.
3. **`refused_by_store` is excluded from the hashed form while it is empty, and committed
   (included, sorted) when it is not.** Every package exported before the field existed has
   no such key and still verifies; a package that lists a refusal cannot have the listing
   stripped or added without changing the digest.
4. Serialise as compact JSON (no whitespace), object keys sorted, arrays in their order,
   non-ASCII characters unescaped, UTF-8. The manifest holds only strings, booleans, `null` and
   integers, so no number formatting rules apply.
5. SHA-256 of those bytes.

`package.json` itself omits `refused_by_store` while it is empty, which matches the hashed form.

## Verifying a package externally

Check, in this order, and fail on the first doubt:

1. The envelope parses and the manifest has the fields above.
2. Entry names are valid, unique and sorted; every `refused_by_store` name is an entry.
3. The files under `artifacts/` are exactly the entries, each with the listed size and hash.
4. The digest recomputed under the rule above equals `digest`.
5. `digest` equals the digest you recorded **out of band** (the `package_digest` of the run,
   or the `X-Evidence-Digest` header of the export). A package re-forged wholesale, files,
   entries and digest together, is self-consistent; only the pinned digest exposes it.

A package with a non-empty `refused_by_store` verifies but is incomplete evidence: the run is
`invalid`, and the listed artifacts were never in the store until recovered (see
`docs/runbooks/closeout.md`). Recovery does not change the package or its digest.

This stdlib-only function implements steps 1 to 4 on an unpacked directory (unzip an archive
first):

```python
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,126}$")


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def manifest_digest(manifest: dict) -> str:
    form = dict(manifest)
    if not form.get("refused_by_store"):
        form.pop("refused_by_store", None)
    stamp = datetime.fromisoformat(form["created_at"]).astimezone(UTC)
    form["created_at"] = stamp.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    text = json.dumps(form, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(text.encode("utf-8"))


def verify_package(root: str) -> list[str]:
    """Problems found; an empty list means the package is internally consistent."""
    base = Path(root)
    try:
        envelope = json.loads((base / "package.json").read_text("utf-8"))
        manifest, digest = envelope["manifest"], envelope["digest"]
        entries = manifest["entries"]
        names = [entry["name"] for entry in entries]
        refused = manifest.get("refused_by_store", [])
    except (OSError, ValueError, KeyError, TypeError):
        return ["package_manifest_invalid"]
    problems: list[str] = []
    if (
        not names
        or names != sorted(set(names))
        or not all(isinstance(n, str) and NAME.match(n) for n in names)
        or refused != sorted(set(refused))
        or not set(refused) <= set(names)
    ):
        return ["package_manifest_invalid"]
    present = {p.name for p in (base / "artifacts").glob("*")}
    problems += [f"unexpected:{n}" for n in sorted(present - set(names))]
    for entry in entries:
        path = base / "artifacts" / entry["name"]
        if not path.is_file():
            problems.append(f"missing:{entry['name']}")
            continue
        data = path.read_bytes()
        if len(data) != entry["size_bytes"] or sha256(data) != entry["content_hash"]:
            problems.append(f"altered:{entry['name']}")
    try:
        if manifest_digest(manifest) != digest:
            problems.append("manifest_digest_mismatch")
    except (ValueError, KeyError, TypeError):
        problems.append("package_manifest_invalid")
    return problems
```
