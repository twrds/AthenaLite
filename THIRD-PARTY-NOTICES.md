# Third-party notices

Project Athena is licensed under Apache-2.0. It ships the packages below, each under its own licence.
`tests/test_licenses.py` checks that every package the app installs is listed here and that none
is under the GPL or AGPL.

## Python packages (installed with the app)

| Package | Licence | Notes |
|---|---|---|
| fastapi | MIT | web framework |
| starlette | BSD-3-Clause | used by fastapi |
| uvicorn | BSD-3-Clause | web server |
| httptools | MIT | uvicorn extra |
| uvloop | MIT or Apache-2.0 | uvicorn extra, not on Windows |
| watchfiles | MIT | uvicorn extra |
| websockets | BSD-3-Clause | uvicorn extra |
| python-dotenv | BSD-3-Clause | uvicorn extra |
| pyyaml | MIT | uvicorn extra |
| colorama | BSD-3-Clause | uvicorn extra on Windows |
| click | BSD-3-Clause | used by uvicorn |
| h11 | MIT | used by uvicorn and httpx |
| sqlalchemy | MIT | database |
| greenlet | MIT or PSF-2.0 | used by sqlalchemy on some platforms |
| httpx | BSD-3-Clause | outbound requests, always through the network guard |
| httpcore | BSD-3-Clause | used by httpx |
| anyio | MIT | used by httpx and starlette |
| sniffio | MIT or Apache-2.0 | used by anyio on older Python |
| exceptiongroup | MIT | used by anyio on older Python |
| idna | BSD-3-Clause | used by httpx |
| certifi | MPL-2.0 | certificate bundle, used unmodified |
| cryptography | Apache-2.0 or BSD-3-Clause | encryption of stored keys |
| cffi | MIT-0 | used by cryptography |
| pycparser | BSD-3-Clause | used by cffi |
| pydantic | MIT | data checks |
| pydantic-core | MIT | used by pydantic |
| annotated-types | MIT | used by pydantic |
| typing-inspection | MIT | used by pydantic |
| typing-extensions | PSF-2.0 | used by several packages |
| annotated-doc | MIT | used by fastapi |
| opentelemetry-api | Apache-2.0 | required by fastapi. The API package only; no exporter is installed, so it sends nothing |
| importlib-metadata | Apache-2.0 | used by opentelemetry-api on older Python |
| zipp | MIT | used by importlib-metadata |
| beautifulsoup4 | MIT | reading web pages |
| soupsieve | MIT | used by beautifulsoup4 |
| segno | BSD-3-Clause | the QR code for reaching Project Athena from a phone |
| pypdf | BSD-3-Clause | reading PDF files |
| pypdfium2 | Apache-2.0 or BSD-3-Clause | drawing PDF pages as pictures for models that can see. Ships PDFium (BSD-3-Clause), with its bundled parts under BSD, MIT, Apache-2.0, ICU and the FreeType License (FreeType is dual-licensed; the FreeType License is used) |
| python-docx | MIT | reading and writing Word files |
| openpyxl | MIT | reading and writing Excel files |
| et-xmlfile | MIT | used by openpyxl |
| python-pptx | MIT | reading and writing PowerPoint files |
| xlsxwriter | BSD-2-Clause | used by python-pptx for charts |
| lxml | BSD-3-Clause | used by python-docx and python-pptx |
| pillow | MIT-CMU (HPND) | images, used by python-pptx |
| charset-normalizer | MIT | reading text files in any encoding |
| python-multipart | Apache-2.0 | file uploads |
| pywin32 | PSF-2.0 | Outlook on this PC: talks to classic Outlook over COM. Windows only |
| tzdata | Apache-2.0 | time zone data for calendar times. Windows only; macOS and Linux have their own |
| graphifyy | Apache-2.0 | vault knowledge graph (Graphify), run as a helper process |
| networkx | BSD-3-Clause | used by graphifyy |
| numpy | BSD-3-Clause (bundled parts 0BSD, MIT, Zlib, CC0-1.0) | used by graphifyy |
| rapidfuzz | MIT | used by graphifyy |
| markdownify | MIT | used by graphifyy for PDF text |
| openai | Apache-2.0 | used by graphifyy to call Ollama and OpenAI-compatible servers |
| anthropic | Apache-2.0 | used by graphifyy to call Anthropic |
| httpx2 | BSD-3-Clause | used by openai and anthropic |
| httpcore2 | BSD-3-Clause | used by httpx2 |
| truststore | MIT | used by httpx2 |
| jiter | MIT | used by openai and anthropic |
| docstring-parser | MIT | used by anthropic |
| tree-sitter | MIT | used by graphifyy |
| tree-sitter-bash | MIT | used by graphifyy |
| tree-sitter-c | MIT | used by graphifyy |
| tree-sitter-c-sharp | MIT | used by graphifyy |
| tree-sitter-cpp | MIT | used by graphifyy |
| tree-sitter-elixir | Apache-2.0 (its classifier says MIT) | used by graphifyy |
| tree-sitter-fortran | MIT | used by graphifyy |
| tree-sitter-go | MIT | used by graphifyy |
| tree-sitter-groovy | MIT | used by graphifyy |
| tree-sitter-java | MIT | used by graphifyy |
| tree-sitter-javascript | MIT | used by graphifyy |
| tree-sitter-json | MIT | used by graphifyy |
| tree-sitter-julia | MIT | used by graphifyy |
| tree-sitter-kotlin | MIT | used by graphifyy |
| tree-sitter-lua | MIT | used by graphifyy |
| tree-sitter-objc | MIT | used by graphifyy |
| tree-sitter-php | MIT | used by graphifyy |
| tree-sitter-powershell | MIT | used by graphifyy |
| tree-sitter-python | MIT | used by graphifyy |
| tree-sitter-ruby | MIT | used by graphifyy |
| tree-sitter-rust | MIT | used by graphifyy |
| tree-sitter-scala | MIT | used by graphifyy |
| tree-sitter-swift | MIT | used by graphifyy |
| tree-sitter-typescript | MIT | used by graphifyy |
| tree-sitter-verilog | MIT | used by graphifyy |
| tree-sitter-zig | MIT | used by graphifyy |

## Desktop app (installed with the app)

| Component | Licence | Notes |
|---|---|---|
| Tauri (tauri, tauri-build, tauri-runtime-wry, wry, tao) | MIT or Apache-2.0 | the desktop window around the app (`desktop/src-tauri`) |
| tauri-plugin-single-instance | MIT or Apache-2.0 | a second start brings the open window forward |
| tauri-plugin-dialog, tauri-plugin-fs, rfd | MIT or Apache-2.0 | the error message when the app cannot start |
| serde_json, libc | MIT or Apache-2.0 | reading the backend's ready line; stopping it on macOS and Linux |
| Other Rust crates the above use | MIT, Apache-2.0, BSD-3-Clause, Zlib, Unicode-3.0, Unlicense, 0BSD, CC0-1.0 or MPL-2.0 | the full list is `desktop/src-tauri/Cargo.lock`. The MPL-2.0 ones (cssparser, cssparser-macros, selectors, dtoa-short, option-ext) are used unmodified |
| PyInstaller bootloader | GPL-2.0 with the bootloader exception | starts the packaged backend. The exception allows shipping it with programs under any licence; PyInstaller itself is a build tool and is not shipped |
| Python | PSF-2.0 | the interpreter inside the packaged backend |
| WebView2 (Windows), WebKit (macOS), WebKitGTK (Linux) | the system's own | the window's web view comes with the system and is not shipped |

## Phone app (iPhone and Android, `mobile/`)

| Component | Licence | Notes |
|---|---|---|
| Tauri (tauri, tauri-build, tauri-runtime-wry, wry, tao) | MIT or Apache-2.0 | the app around the web view |
| tauri-plugin-deep-link, tauri-plugin-notification, tauri-plugin-biometric, tauri-plugin-haptics | MIT or Apache-2.0 | the QR code link, notifications, the app lock, a light tap on send |
| hyper, hyper-util, http-body-util, bytes, futures-util, tokio | MIT | the relay on the phone's loopback (`mobile/src-tauri/src/relay.rs`) |
| reqwest, rustls, url | MIT or Apache-2.0 (rustls also ISC) | the connection to the computer |
| webpki-roots | CDLA-Permissive-2.0 | the root certificates for https addresses |
| keyring | MIT or Apache-2.0 | the device key in the Keychain on iPhone |
| objc2-foundation | MIT | finding the folder the app shares with its Share extension on iPhone |
| objc2 | MIT | the iPhone keyboard without the web view's form bar, and opening TestFlight |
| sha2 | MIT or Apache-2.0 | checking an app update the computer hands over |
| getrandom, subtle, serde, serde_json | MIT or Apache-2.0 (subtle BSD-3-Clause) | the relay's secret and comparing it |
| Other Rust crates the above use | MIT, Apache-2.0, BSD-3-Clause, ISC, Zlib, Unicode-3.0, Unlicense, 0BSD, CC0-1.0, CDLA-Permissive-2.0 or MPL-2.0 | the full list is `mobile/src-tauri/Cargo.lock`. The MPL-2.0 ones (cssparser, cssparser-macros, selectors, dtoa-short, option-ext) are used unmodified. Crates offered under a choice of licences that includes LGPL or BSL (r-efi, ryu) are used under MIT or Apache-2.0 |
| WebKit (iPhone), Android System WebView | the system's own | the web view comes with the phone and is not shipped |

## Browser code (installed with the app)

One bundled file, `static/vendor/prosemirror/prosemirror.js`, is the rich text editor of the Notes
screen. Its licence texts are in `static/vendor/prosemirror/LICENSES.txt`.

| Package | Licence | Notes |
|---|---|---|
| prosemirror-model, prosemirror-state, prosemirror-view, prosemirror-transform | MIT | the editor (ProseMirror) |
| prosemirror-commands, prosemirror-history, prosemirror-keymap, prosemirror-inputrules, prosemirror-schema-list | MIT | editing commands, undo, keys, typed markdown shortcuts, lists |
| prosemirror-dropcursor, prosemirror-gapcursor, prosemirror-tables, prosemirror-search | MIT | parts of the bundle; Notes uses the tables |
| prosemirror-markdown | MIT | reading and writing notes as markdown |
| orderedmap, rope-sequence, w3c-keyname | MIT | used by ProseMirror |
| markdown-it | MIT | reads markdown for prosemirror-markdown |
| mdurl, uc.micro, linkify-it, punycode.js | MIT | used by markdown-it |
| entities | BSD-2-Clause | used by markdown-it |

## Development only (not shipped)

| Package | Licence |
|---|---|
| pytest | MIT |
| ruff | MIT |
| jsdom | MIT |
| PyInstaller | GPL-2.0 with the bootloader exception (build tool) |
| @tauri-apps/cli | MIT or Apache-2.0 |

## Artwork

The Project Athena mark (`static/img/mark.svg`) and the app icons made from it are part of this
project and covered by its licence.
