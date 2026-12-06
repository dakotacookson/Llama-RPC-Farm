# Third-Party Licenses — Llama RPC Farm

Llama RPC Farm's own code is licensed **AGPL-3.0** (see `LICENSE`). This file
lists the third-party components it uses, their licenses, and the obligations
we keep. It is informational, not legal advice.

AGPL note: because the project is AGPL-3.0, running a modified version as a
network service requires offering the corresponding source. The components
below do not change that; they are permissive or weakly-copyleft dependencies
used as-is.

## Runtime engines (downloaded at install time, never vendored)

| Component | License | Notes |
|-----------|---------|-------|
| llama.cpp (`llama-server`, `ggml-rpc-server`) | MIT — Copyright (c) 2023-2026 The ggml authors | Downloaded/launched via generated scripts; not copied into this repo. |
| llama-swap (mostlygeek) | MIT | Binary downloaded by the user; configured over HTTP; not copied into this repo. |

## Python dependencies (`requirements.txt` and their transitive deps)

Direct dependencies:

| Package | License |
|---------|---------|
| fastapi, pyyaml, ruamel.yaml, mcp, markitdown, python-docx, openpyxl, croniter, litellm (core), pydantic | MIT |
| uvicorn, starlette, jinja2, httpx, websockets, numpy, pypdf, python-dotenv, qrcode | BSD-3-Clause |
| huggingface_hub, hf_xet, openai, cryptography | Apache-2.0 (cryptography is Apache-2.0 OR BSD-3-Clause) |
| `markitdown[all]` extras | mammoth BSD-2-Clause; pdfminer.six / python-pptx / pydub MIT; pandas / lxml BSD-3-Clause; SpeechRecognition / olefile / xlrd BSD; magika Apache-2.0 |
| `onnxruntime` | MIT |
| `tokenizers` | Apache-2.0 |
| pytest, pyfakefs | MIT / Apache-2.0 (development/test only) |

Transitive dependencies are permissive (MIT, BSD, Apache-2.0, PSF) except two
weak, file-level copyleft packages: **certifi** and **tqdm** are MPL-2.0 (tqdm
is MPL-2.0 AND MIT). Both are used unmodified as pip dependencies.

**PyInstaller** (packaging/build only, not a runtime requirement) is
GPL-2.0-or-later **with the PyInstaller bootloader exception**, which permits
packaging and distributing non-free applications.

**litellm** is MIT for the core package. Its `litellm/enterprise/` subtree and
the `litellm-enterprise` wheel (pulled only by the optional `proxy` extra) are
separately licensed; this project does **not** install or use that extra.

**No GPL/AGPL/LGPL runtime dependency** is required by `requirements.txt`.
The old paramiko/SSH dependency was removed; `licenses/LGPL-2.1.txt` is no
longer shipped for that reason.

## Vendored frontend code (`ui/static/vendor/`)

| Component | License | License file |
|-----------|---------|--------------|
| Ace editor | BSD-3-Clause — Copyright (c) 2010 Ajax.org B.V. | `ace/LICENSE` |
| Font Awesome Free 6 | Icons CC BY 4.0 · Fonts SIL OFL 1.1 · Code MIT | `fontawesome/LICENSE.txt`; visible UI credit: “Icons: Font Awesome Free (CC BY 4.0)” |
| xterm.js + addon-fit | MIT | `xterm/LICENSE` |
| marked | MIT | `marked/LICENSE.md` |
| DOMPurify | Apache-2.0 OR MPL-2.0 | `dompurify/LICENSE` |
| Mermaid | MIT | `mermaid/LICENSE` |
| highlight.js | BSD-3-Clause | `highlight/LICENSE` |

Fonts: **Inter** and **JetBrains Mono** are loaded from Google Fonts and are
licensed under the **SIL Open Font License 1.1**; commercial use is allowed.

## Container images (pulled at runtime, not redistributed)

| Image | License |
|-------|---------|
| `qdrant/qdrant` | Apache-2.0 |
| `searxng/searxng` | AGPL-3.0 (compatible with this project's AGPL) |
| `ghcr.io/open-webui/open-terminal` | MIT |
| `ghcr.io/dakotacookson/llama-rpc-farm*` | AGPL-3.0 (this project) |

## External tools and catalogs (user-installed / third-party services)

- **uv** (MIT/Apache-2.0), **Node.js** (MIT), **Docker** (Apache-2.0),
  **llama.cpp** / **llama-swap** (MIT) — installed by the user at runtime.
- **Obsidian** is proprietary software installed by the user (the farm only
  talks to its Local REST API plugin); it is not redistributed by this project.
- Catalog/metadata sources — **SkillMD / skills.sh**, **PromptMD**,
  **MCP Registry**, **awesome-opencode** — are separate projects/services. The
  farm adapts their public APIs; content and package licenses belong to their
  authors. MCP servers and plugins are installed by the admin at runtime, not
  bundled.

## Model weights

Model **weights** (Llama, Qwen, Mistral, DeepSeek, etc.) are **not** covered by
this project's license or the licenses above. Each model has its own terms
(community licenses, Apache-2.0, MIT, etc.) that may restrict commercial use,
redistribution, or require registration. The farm grants no rights to any model;
you must comply with each model's license.

## Optional local reranker (fetched at runtime, never vendored)

The optional ONNX cross-encoder (`Xenova/ms-marco-MiniLM-L-6-v2`, a conversion of
`cross-encoder/ms-marco-MiniLM-L-6-v2`, **Apache-2.0**) is **not distributed with
this repo**. The farm stores only the download URL; an admin fetches the
weights into `config/farm_addons/rerank` at runtime (Settings → Memory →
Download ONNX model, or the download API). No model files are tracked in git.
Users are responsible for the current upstream model-card terms; without the
model, the deterministic lexical reranker is used.

## Attribution notices to keep

- **Font Awesome Free** — CC BY 4.0 requires attribution; the UI shows a visible
  credit and `LICENSE.txt` is shipped. Do not strip the attribution comments.
- **Ace** — retain the BSD-3 copyright/permission notice in `ace/LICENSE`.
- **llama.cpp / llama-swap** — retain their MIT copyright/permission notices in
  any redistribution of their binaries.
- Do not claim endorsement by llama.cpp, llama-swap, Hugging Face, OpenAI,
  FortAwesome, Google, Qdrant, SearXNG, or Open WebUI. Use “compatible with” /
  “manager for” wording.

---
*Informational only — have counsel review before a commercial launch.*
