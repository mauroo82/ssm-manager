# Vendored front-end libraries

These files are served locally by Flask instead of being loaded from a CDN, so that:

- a compromised or hijacked CDN cannot inject code into the app window (the UI
  can drive the local API, which starts AWS sessions);
- the UI renders correctly without internet access.

| Library | Version | License | Source package (npm) | Package integrity (npm registry) |
|---|---|---|---|---|
| Bootstrap | 5.3.8 | MIT (`bootstrap/LICENSE`) | `bootstrap@5.3.8` | `sha512-HP1SZDqaLDPwsNiqRqi5NcP0SSXciX2s9E+RyqJIIqGo+vJeN5AJVM98CXmW/Wux0nQ5L7jeWUdplCEf0Ee+tg==` |
| Bootstrap Icons | 1.13.1 | MIT (`bootstrap-icons/LICENSE`) | `bootstrap-icons@1.13.1` | `sha512-ijombt4v6bv5CLeXvRWKy7CuM3TRTuPEuGaGKvTV5cz65rQSY8RQ2JcHt6b90cBBAC7s8fsf2EkQDldzCoXUjw==` |

Files taken unmodified from the packages:

| Local path | Path inside the package |
|---|---|
| `bootstrap/css/bootstrap.min.css` | `dist/css/bootstrap.min.css` |
| `bootstrap/js/bootstrap.bundle.min.js` | `dist/js/bootstrap.bundle.min.js` |
| `bootstrap-icons/bootstrap-icons.min.css` | `font/bootstrap-icons.min.css` |
| `bootstrap-icons/fonts/bootstrap-icons.woff2` | `font/fonts/bootstrap-icons.woff2` |
| `bootstrap-icons/fonts/bootstrap-icons.woff` | `font/fonts/bootstrap-icons.woff` |

## How to update

```bash
npm pack bootstrap@<version> bootstrap-icons@<version>   # npm verifies the sha512 integrity
tar -xzf bootstrap-<version>.tgz && tar -xzf bootstrap-icons-<version>.tgz
# copy the files listed above, then update this table and the version comments
```

`build.ps1` bundles this folder via `--add-data "static/vendor;static/vendor"`.

`vendor-manifest.json` is the machine-readable version of the table above:
`generate_sbom.py` reads it to list these libraries (with their npm integrity
hash) in the release SBOM. **Update it together with the files.**
