# Third-party notices

This project is licensed under Apache-2.0. Its runtime image and Python
distribution include third-party packages under their own permissive licenses:

- **pypdf** — BSD-3-Clause. Copyright the pypdf contributors. Full license text
  is included in the package distribution (`pypdf-*.dist-info/licenses/LICENSE`).
- **pypdfium2** — Apache-2.0 / BSD-3-Clause. Includes PDFium (BSD-style) and
  other bundled dependency licenses; the full set is included in the package
  distribution (`pypdfium2-*.dist-info/licenses/`).
- **Pillow** — MIT-CMU (HPND). Full license text is included in the package
  distribution (`pillow-*.dist-info/licenses/LICENSE`).
- **cryptography** — Apache-2.0 OR BSD-3-Clause. Used for encrypted PDF
  decryption and includes OpenSSL under Apache-2.0; full license texts are
  included in the package distribution (`cryptography-*.dist-info/licenses/`).
- The `python:3.12-slim` base image includes Python and Debian runtime
  components under their respective licenses.

Open WebUI and Bifrost are separate services and are not bundled in this
repository or its image; review their licenses separately when redistributing
or combining them.
