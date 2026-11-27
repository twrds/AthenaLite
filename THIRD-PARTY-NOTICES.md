# Third-party notices

Athena Lite is licensed under Apache-2.0. It ships the packages below, each under its own licence.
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
| pypdf | BSD-3-Clause | reading PDF files |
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

## Development only (not shipped)

| Package | Licence |
|---|---|
| pytest | MIT |
| ruff | MIT |
| jsdom | MIT |

## Artwork

The Athena Lite mark and app icons are part of this project and covered by its licence.
