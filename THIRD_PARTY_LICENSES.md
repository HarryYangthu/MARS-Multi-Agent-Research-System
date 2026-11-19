# 第三方运行时依赖

采集自从零安装环境的 Python METADATA 和前端 node_modules 中的 package.json；版本以本表为准。
Python 包含激活的运行时 extra 及传递依赖；前端依据 package-lock.json 排除仅开发依赖。
“非宽松”标出声明含 copyleft 条款的包；OR 表达式中的宽松分支可由发布者另行选择。
本表不覆盖另行下载的 Python、Node、Git、编码代理安装器；离线包构建时另核其分发条款。

## 非宽松与待核实

| 生态 | 包 | 版本 | 许可证 | 分类 |
| --- | --- | --- | --- | --- |
| Python | certifi | 2026.10.23 | Mozilla Public License 2.0 (MPL 2.0) | 非宽松 |
| Python | litellm-enterprise | 0.1.83.post1 | LicenseRef-Proprietary | 待核实 |
| Python | orjson | 3.13.0 | MPL-2.0 AND (Apache-2.0 OR MIT) | 非宽松 |
| Python | psycopg | 3.3.9 | LGPL-3.0-only | 非宽松 |
| Python | psycopg-binary | 3.3.9 | LGPL-3.0-only | 非宽松 |
| Python | pymupdf | 2.1 | Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License | 非宽松 |
| Python | pymupdf_layout | 2.1 | UNKNOWN | 待核实 |
| Python | pymupdf4llm | 2.1 | UNKNOWN | 待核实 |
| Python | tiktoken | 0.14.0 | UNKNOWN | 待核实 |
| Python | tqdm | 4.70.1 | MPL-2.0 AND MIT | 非宽松 |
| 前端 | dompurify | 3.4.17 | (MPL-2.0 OR Apache-2.0) | 非宽松 |
| 前端 | khroma | 2.1.0 | UNKNOWN | 待核实 |

## Python（178 项）

| 包 | 版本 | 关系 | 许可证 | 来源 |
| --- | --- | --- | --- | --- |
| aiohappyeyeballs | 2.7.1 | 传递 | Python Software Foundation License | METADATA |
| aiohttp | 3.14.5 | 传递 | Apache-2.0 AND MIT | METADATA |
| aiosignal | 1.4.0 | 传递 | Apache Software License | METADATA |
| aiosqlite | 0.22.1 | 传递 | MIT License | METADATA |
| alembic | 1.20.1 | 传递 | MIT | METADATA |
| annotated-doc | 0.0.7 | 传递 | MIT | METADATA |
| annotated-types | 0.8.0 | 传递 | MIT | METADATA |
| anyio | 4.16.0 | 传递 | MIT | METADATA |
| APScheduler | 3.11.3 | 传递 | MIT License | METADATA |
| attrs | 26.1.0 | 传递 | MIT | METADATA |
| azure-core | 1.41.0 | 传递 | MIT | METADATA |
| azure-identity | 1.27.0 | 传递 | MIT | METADATA |
| azure-storage-blob | 12.31.1 | 传递 | MIT License | METADATA |
| backoff | 2.2.1 | 传递 | MIT License | METADATA |
| backports.zstd | 1.8.0 | 传递 | PSF-2.0 | METADATA |
| boto3 | 1.44.6 | 传递 | Apache-2.0 | METADATA |
| botocore | 1.44.6 | 传递 | Apache-2.0 | METADATA |
| certifi | 2026.10.23 | 传递 | Mozilla Public License 2.0 (MPL 2.0) | METADATA |
| cffi | 2.1.1 | 传递 | MIT-0 | METADATA |
| charset-normalizer | 3.5.2 | 传递 | MIT | METADATA |
| click | 8.5.1 | 传递 | BSD-3-Clause | METADATA |
| colorlog | 6.12.0 | 传递 | MIT License | METADATA |
| contourpy | 1.4.0 | 传递 | BSD-3-Clause | METADATA |
| courlan | 1.5.0 | 传递 | Apache-2.0 | METADATA |
| croniter | 7.0.0 | 传递 | MIT | METADATA |
| cryptography | 50.0.2 | 传递 | Apache-2.0 OR BSD-3-Clause | METADATA |
| cycler | 0.12.1 | 传递 | BSD License | METADATA |
| dateparser | 1.5.1 | 传递 | BSD-3-Clause | METADATA |
| ddgs | 9.16.1 | 直接 | MIT | METADATA |
| distro | 1.9.0 | 传递 | Apache Software License | METADATA |
| dnspython | 2.9.2 | 传递 | ISC | METADATA |
| email-validator | 2.4.0 | 传递 | The Unlicense (Unlicense) | METADATA |
| et_xmlfile | 2.0.0 | 传递 | MIT License | METADATA |
| Expression | 5.8.0 | 传递 | MIT | METADATA |
| fastapi | 0.165.0 | 直接 | MIT | METADATA |
| fastapi-sso | 0.23.0 | 传递 | MIT License | METADATA |
| fastuuid | 0.14.0 | 传递 | BSD License | METADATA |
| filelock | 4.2.12 | 传递 | MIT | METADATA |
| flatbuffers | 25.12.19 | 传递 | Apache Software License | METADATA |
| fonttools | 4.68.0 | 传递 | MIT | METADATA |
| frozenlist | 1.8.0 | 传递 | Apache-2.0 | METADATA |
| fsspec | 2026.9.0 | 传递 | BSD-3-Clause | METADATA |
| granian | 2.8.8 | 传递 | BSD License | METADATA |
| gunicorn | 23.0.0 | 传递 | MIT License | METADATA |
| h11 | 0.16.0 | 传递 | MIT License | METADATA |
| h2 | 4.4.1 | 传递 | MIT | METADATA |
| h5py | 3.16.0 | 直接 | BSD-3-Clause | METADATA |
| hf-xet | 1.8.0 | 传递 | Apache-2.0 | METADATA |
| hiredis | 3.5.0 | 传递 | MIT License | METADATA |
| hpack | 4.2.0 | 传递 | MIT | METADATA |
| htmldate | 1.11.0 | 传递 | Apache-2.0 | METADATA |
| httpcore | 1.0.9 | 传递 | BSD-3-Clause | METADATA |
| httpcore2 | 2.16.2 | 传递 | BSD-3-Clause | METADATA |
| httpx | 0.28.1 | 直接 | BSD License | METADATA |
| httpx2 | 2.16.2 | 传递 | BSD-3-Clause | METADATA |
| huggingface_hub | 2.4.0 | 传递 | Apache Software License | METADATA |
| hyperframe | 6.1.0 | 传递 | MIT License | METADATA |
| idna | 3.20 | 传递 | BSD-3-Clause | METADATA |
| importlib_metadata | 8.9.0 | 传递 | Apache-2.0 | METADATA |
| inquirerpy | 0.3.4 | 传递 | MIT License | METADATA |
| isodate | 0.7.2 | 传递 | BSD License | METADATA |
| Jinja2 | 3.1.6 | 传递 | BSD License | METADATA |
| jiter | 0.19.0 | 传递 | MIT | METADATA |
| jmespath | 1.1.0 | 传递 | MIT License | METADATA |
| jsonpatch | 1.47 | 传递 | BSD-3-Clause | METADATA |
| jsonpointer | 3.12 | 传递 | BSD-3-Clause | METADATA |
| jsonschema | 4.26.0 | 传递 | MIT | METADATA |
| jsonschema-specifications | 2025.9.1 | 传递 | MIT | METADATA |
| jusText | 3.0.2 | 传递 | BSD License | METADATA |
| kiwisolver | 1.5.1 | 传递 | BSD License | METADATA |
| langchain-core | 1.8.3 | 传递 | MIT License | METADATA |
| langchain-protocol | 0.0.22 | 传递 | MIT License | METADATA |
| langgraph | 1.2.23 | 直接 | MIT | METADATA |
| langgraph-checkpoint | 4.3.2 | 传递 | MIT | METADATA |
| langgraph-checkpoint-sqlite | 3.1.3 | 直接 | MIT | METADATA |
| langgraph-prebuilt | 1.1.3 | 传递 | MIT | METADATA |
| langgraph-sdk | 0.4.14 | 传递 | MIT | METADATA |
| langsmith | 0.15.0 | 传递 | MIT | METADATA |
| litellm | 1.110.1 | 直接 | MIT | METADATA |
| litellm-enterprise | 0.1.83.post1 | 传递 | LicenseRef-Proprietary | METADATA |
| litellm-proxy | 1.110.1 | 传递 | MIT | METADATA |
| litellm-proxy-extras | 0.4.114.post1 | 传递 | MIT | METADATA |
| lxml | 6.1.3 | 传递 | BSD-3-Clause | METADATA |
| lxml_html_clean | 0.4.6 | 传递 | BSD-3-Clause | METADATA |
| Mako | 1.4.3 | 传递 | MIT | METADATA |
| markdown-it-py | 4.3.0 | 传递 | MIT License | METADATA |
| MarkupSafe | 3.0.4 | 传递 | BSD-3-Clause | METADATA |
| matplotlib | 3.11.2 | 直接 | Python Software Foundation License | METADATA |
| mcp | 2.3.0 | 直接 | MIT License | METADATA |
| mcp-types | 2.3.0 | 传递 | MIT License | METADATA |
| mdurl | 0.1.2 | 传递 | MIT License | METADATA |
| mistune | 3.4.0 | 直接 | BSD License | METADATA |
| msal | 1.39.0 | 传递 | MIT License | METADATA |
| msal-extensions | 1.3.1 | 传递 | MIT License | METADATA |
| multidict | 7.2.1 | 传递 | Apache-2.0 | METADATA |
| networkx | 3.7 | 传递 | BSD-3-Clause | METADATA |
| numpy | 2.5.5 | 直接 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | METADATA |
| oauthlib | 4.0.1 | 传递 | BSD-3-Clause | METADATA |
| onnxruntime | 1.32.0 | 传递 | MIT License | METADATA |
| openai | 3.55.1 | 传递 | Apache-2.0 | METADATA |
| openpyxl | 3.1.5 | 直接 | MIT License | METADATA |
| opentelemetry-api | 1.45.2 | 传递 | Apache-2.0 | METADATA |
| optuna | 5.1.0 | 直接 | MIT License | METADATA |
| orjson | 3.13.0 | 传递 | MPL-2.0 AND (Apache-2.0 OR MIT) | METADATA |
| ormsgpack | 1.13.1 | 传递 | Apache-2.0 OR MIT | METADATA |
| packaging | 26.3 | 传递 | Apache-2.0 OR BSD-2-Clause | METADATA |
| pfzy | 0.3.4 | 传递 | MIT License | METADATA |
| pillow | 13.0.0 | 传递 | MIT-CMU | METADATA |
| polars | 1.44.2 | 传递 | MIT License | METADATA |
| polars-runtime-32 | 1.44.2 | 传递 | MIT License | METADATA |
| primp | 2.0.1 | 传递 | MIT License | METADATA |
| prompt_toolkit | 3.0.53 | 传递 | BSD License | METADATA |
| propcache | 0.5.4 | 传递 | Apache-2.0 | METADATA |
| protobuf | 7.36.2 | 传递 | 3-Clause BSD License | METADATA |
| psutil | 7.2.2 | 传递 | BSD-3-Clause | METADATA |
| psycopg | 3.3.9 | 传递 | LGPL-3.0-only | METADATA |
| psycopg-binary | 3.3.9 | 传递 | LGPL-3.0-only | METADATA |
| pycparser | 3.12 | 传递 | BSD-3-Clause | METADATA |
| pydantic | 2.14.4 | 直接 | MIT | METADATA |
| pydantic_core | 2.50.5 | 传递 | MIT | METADATA |
| pydantic-settings | 2.16.3 | 传递 | MIT | METADATA |
| Pygments | 2.21.0 | 传递 | BSD-2-Clause | METADATA |
| PyJWT | 2.15.1 | 传递 | MIT | METADATA |
| pymupdf | 2.1 | 直接 | Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License | METADATA |
| pymupdf_layout | 2.1 | 传递 | UNKNOWN | METADATA |
| pymupdf4llm | 2.1 | 传递 | UNKNOWN | METADATA |
| PyNaCl | 1.6.2 | 传递 | Apache Software License | METADATA |
| pyparsing | 3.3.3 | 传递 | MIT | METADATA |
| pyroscope-io | 0.8.16 | 传递 | Apache Software License | METADATA |
| python-dateutil | 2.9.0.post0 | 传递 | BSD License / Apache Software License | METADATA |
| python-docx | 1.2.0 | 直接 | MIT License | METADATA |
| python-dotenv | 1.2.4 | 传递 | BSD-3-Clause | METADATA |
| python-multipart | 0.0.34 | 传递 | Apache-2.0 | METADATA |
| pytz | 2026.6 | 传递 | MIT License | METADATA |
| PyYAML | 6.0.3 | 直接 | MIT License | METADATA |
| redis | 8.1.0 | 传递 | MIT | METADATA |
| referencing | 0.37.0 | 传递 | MIT | METADATA |
| regex | 2026.11.19 | 传递 | Apache-2.0 AND CNRI-Python | METADATA |
| requests | 2.34.2 | 传递 | Apache Software License | METADATA |
| requests-toolbelt | 1.0.0 | 传递 | Apache Software License | METADATA |
| RestrictedPython | 8.5 | 传递 | ZPL-2.1 | METADATA |
| rich | 13.9.4 | 传递 | MIT License | METADATA |
| rpds-py | 2026.9.1 | 传递 | MIT | METADATA |
| rq | 2.12.0 | 传递 | BSD-2-Clause | METADATA |
| s3transfer | 0.19.3 | 传递 | Apache Software License | METADATA |
| scipy | 1.18.1 | 直接 | BSD License | METADATA |
| semver | 3.1.2 | 传递 | BSD-3-Clause | METADATA |
| shellingham | 1.5.4 | 传递 | ISC License (ISCL) | METADATA |
| six | 1.17.0 | 传递 | MIT License | METADATA |
| sniffio | 1.3.1 | 传递 | MIT License / Apache Software License | METADATA |
| socksio | 1.0.0 | 传递 | MIT License | METADATA |
| soundfile | 0.14.0 | 传递 | BSD License | METADATA |
| SQLAlchemy | 2.1.9 | 传递 | MIT | METADATA |
| sqlite-vec | 0.1.9 | 传递 | MIT License, Apache License, Version 2.0 | METADATA |
| sse-starlette | 3.7.0 | 传递 | BSD-3-Clause | METADATA |
| starlette | 1.10.0 | 传递 | BSD-3-Clause | METADATA |
| tabulate | 0.10.0 | 传递 | MIT | METADATA |
| tenacity | 9.2.1 | 传递 | Apache-2.0 | METADATA |
| tiktoken | 0.14.0 | 传递 | UNKNOWN | METADATA |
| tokenizers | 0.23.3 | 传递 | Apache Software License | METADATA |
| tomlkit | 0.15.2 | 传递 | MIT | METADATA |
| tqdm | 4.70.1 | 传递 | MPL-2.0 AND MIT | METADATA |
| trafilatura | 2.3.1 | 直接 | Apache-2.0 | METADATA |
| truststore | 0.10.5 | 传递 | MIT | METADATA |
| typer | 0.29.2 | 直接 | MIT | METADATA |
| typing_extensions | 4.16.0 | 传递 | PSF-2.0 | METADATA |
| typing-inspection | 0.4.5 | 传递 | MIT | METADATA |
| tzlocal | 5.4.5 | 传递 | MIT | METADATA |
| urllib3 | 2.8.0 | 传递 | MIT | METADATA |
| uuid_utils | 0.19.0 | 传递 | BSD-3-Clause | METADATA |
| uvicorn | 0.54.0 | 直接 | BSD-3-Clause | METADATA |
| uvloop | 0.23.0 | 传递 | Apache Software License / MIT License | METADATA |
| wcwidth | 0.9.4 | 传递 | MIT License | METADATA |
| websockets | 15.0.1 | 传递 | BSD License | METADATA |
| xxhash | 4.1.0 | 传递 | BSD-2-Clause | METADATA |
| yarl | 1.25.1 | 传递 | Apache-2.0 | METADATA |
| zipp | 4.1.2 | 传递 | MIT | METADATA |
| zstandard | 0.25.0 | 传递 | BSD-3-Clause | METADATA |

## 前端（237 项）

| 包 | 版本 | 关系 | 许可证 | 来源 |
| --- | --- | --- | --- | --- |
| @antfu/install-pkg | 2.1.0 | 传递 | MIT | node_modules/@antfu/install-pkg/package.json |
| @braintree/sanitize-url | 7.1.2 | 传递 | MIT | node_modules/@braintree/sanitize-url/package.json |
| @chevrotain/cst-dts-gen | 11.0.3 | 传递 | Apache-2.0 | node_modules/@chevrotain/cst-dts-gen/package.json |
| lodash-es | 4.17.21 | 传递 | MIT | node_modules/@chevrotain/cst-dts-gen/node_modules/lodash-es/package.json |
| @chevrotain/gast | 11.0.3 | 传递 | Apache-2.0 | node_modules/@chevrotain/gast/package.json |
| lodash-es | 4.17.21 | 传递 | MIT | node_modules/@chevrotain/gast/node_modules/lodash-es/package.json |
| @chevrotain/regexp-to-ast | 11.0.3 | 传递 | Apache-2.0 | node_modules/@chevrotain/regexp-to-ast/package.json |
| @chevrotain/types | 11.0.3 | 传递 | Apache-2.0 | node_modules/@chevrotain/types/package.json |
| @chevrotain/utils | 11.0.3 | 传递 | Apache-2.0 | node_modules/@chevrotain/utils/package.json |
| @iconify/types | 2.0.0 | 传递 | MIT | node_modules/@iconify/types/package.json |
| @iconify/utils | 3.1.7 | 传递 | MIT | node_modules/@iconify/utils/package.json |
| @mermaid-js/parser | 0.6.3 | 传递 | MIT | node_modules/@mermaid-js/parser/package.json |
| @types/d3 | 7.4.3 | 传递 | MIT | node_modules/@types/d3/package.json |
| @types/d3-array | 3.2.2 | 传递 | MIT | node_modules/@types/d3-array/package.json |
| @types/d3-axis | 3.0.6 | 传递 | MIT | node_modules/@types/d3-axis/package.json |
| @types/d3-brush | 3.0.6 | 传递 | MIT | node_modules/@types/d3-brush/package.json |
| @types/d3-chord | 3.0.6 | 传递 | MIT | node_modules/@types/d3-chord/package.json |
| @types/d3-color | 3.1.3 | 传递 | MIT | node_modules/@types/d3-color/package.json |
| @types/d3-contour | 3.0.6 | 传递 | MIT | node_modules/@types/d3-contour/package.json |
| @types/d3-delaunay | 6.0.4 | 传递 | MIT | node_modules/@types/d3-delaunay/package.json |
| @types/d3-dispatch | 3.0.7 | 传递 | MIT | node_modules/@types/d3-dispatch/package.json |
| @types/d3-drag | 3.0.7 | 传递 | MIT | node_modules/@types/d3-drag/package.json |
| @types/d3-dsv | 3.0.7 | 传递 | MIT | node_modules/@types/d3-dsv/package.json |
| @types/d3-ease | 3.0.2 | 传递 | MIT | node_modules/@types/d3-ease/package.json |
| @types/d3-fetch | 3.0.7 | 传递 | MIT | node_modules/@types/d3-fetch/package.json |
| @types/d3-force | 3.0.10 | 传递 | MIT | node_modules/@types/d3-force/package.json |
| @types/d3-format | 3.0.4 | 传递 | MIT | node_modules/@types/d3-format/package.json |
| @types/d3-geo | 3.1.1 | 传递 | MIT | node_modules/@types/d3-geo/package.json |
| @types/d3-hierarchy | 3.1.7 | 传递 | MIT | node_modules/@types/d3-hierarchy/package.json |
| @types/d3-interpolate | 3.0.4 | 传递 | MIT | node_modules/@types/d3-interpolate/package.json |
| @types/d3-path | 3.1.1 | 传递 | MIT | node_modules/@types/d3-path/package.json |
| @types/d3-polygon | 3.0.2 | 传递 | MIT | node_modules/@types/d3-polygon/package.json |
| @types/d3-quadtree | 3.0.6 | 传递 | MIT | node_modules/@types/d3-quadtree/package.json |
| @types/d3-random | 3.0.4 | 传递 | MIT | node_modules/@types/d3-random/package.json |
| @types/d3-scale | 4.0.9 | 传递 | MIT | node_modules/@types/d3-scale/package.json |
| @types/d3-scale-chromatic | 3.1.0 | 传递 | MIT | node_modules/@types/d3-scale-chromatic/package.json |
| @types/d3-selection | 3.0.12 | 传递 | MIT | node_modules/@types/d3-selection/package.json |
| @types/d3-shape | 3.2.0 | 传递 | MIT | node_modules/@types/d3-shape/package.json |
| @types/d3-time | 3.0.4 | 传递 | MIT | node_modules/@types/d3-time/package.json |
| @types/d3-time-format | 4.0.3 | 传递 | MIT | node_modules/@types/d3-time-format/package.json |
| @types/d3-timer | 3.0.2 | 传递 | MIT | node_modules/@types/d3-timer/package.json |
| @types/d3-transition | 3.0.9 | 传递 | MIT | node_modules/@types/d3-transition/package.json |
| @types/d3-zoom | 3.0.9 | 传递 | MIT | node_modules/@types/d3-zoom/package.json |
| @types/debug | 4.1.13 | 传递 | MIT | node_modules/@types/debug/package.json |
| @types/estree | 1.0.9 | 传递 | MIT | node_modules/@types/estree/package.json |
| @types/estree-jsx | 1.0.5 | 传递 | MIT | node_modules/@types/estree-jsx/package.json |
| @types/geojson | 7946.0.16 | 传递 | MIT | node_modules/@types/geojson/package.json |
| @types/hast | 3.0.5 | 传递 | MIT | node_modules/@types/hast/package.json |
| @types/mdast | 4.0.4 | 传递 | MIT | node_modules/@types/mdast/package.json |
| @types/ms | 2.1.0 | 传递 | MIT | node_modules/@types/ms/package.json |
| @types/prop-types | 15.7.15 | 传递 | MIT | node_modules/@types/prop-types/package.json |
| @types/react | 18.3.12 | 传递 | MIT | node_modules/@types/react/package.json |
| @types/trusted-types | 2.0.7 | 传递 | MIT | node_modules/@types/trusted-types/package.json |
| @types/unist | 3.0.3 | 传递 | MIT | node_modules/@types/unist/package.json |
| @ungap/structured-clone | 1.4.0 | 传递 | ISC | node_modules/@ungap/structured-clone/package.json |
| bail | 2.0.2 | 传递 | MIT | node_modules/bail/package.json |
| ccount | 2.0.1 | 传递 | MIT | node_modules/ccount/package.json |
| character-entities | 2.0.2 | 传递 | MIT | node_modules/character-entities/package.json |
| character-entities-html4 | 2.1.0 | 传递 | MIT | node_modules/character-entities-html4/package.json |
| character-entities-legacy | 3.0.0 | 传递 | MIT | node_modules/character-entities-legacy/package.json |
| character-reference-invalid | 2.0.1 | 传递 | MIT | node_modules/character-reference-invalid/package.json |
| chevrotain | 11.0.3 | 传递 | Apache-2.0 | node_modules/chevrotain/package.json |
| chevrotain-allstar | 0.3.1 | 传递 | MIT | node_modules/chevrotain-allstar/package.json |
| lodash-es | 4.17.21 | 传递 | MIT | node_modules/chevrotain/node_modules/lodash-es/package.json |
| comma-separated-tokens | 2.0.3 | 传递 | MIT | node_modules/comma-separated-tokens/package.json |
| commander | 7.2.0 | 传递 | MIT | node_modules/commander/package.json |
| cose-base | 1.0.3 | 传递 | MIT | node_modules/cose-base/package.json |
| csstype | 3.2.3 | 传递 | MIT | node_modules/csstype/package.json |
| cytoscape | 3.35.0 | 传递 | MIT | node_modules/cytoscape/package.json |
| cytoscape-cose-bilkent | 4.1.0 | 传递 | MIT | node_modules/cytoscape-cose-bilkent/package.json |
| cytoscape-fcose | 2.2.0 | 传递 | MIT | node_modules/cytoscape-fcose/package.json |
| cose-base | 2.2.0 | 传递 | MIT | node_modules/cytoscape-fcose/node_modules/cose-base/package.json |
| layout-base | 2.0.1 | 传递 | MIT | node_modules/cytoscape-fcose/node_modules/layout-base/package.json |
| d3 | 7.9.2 | 传递 | ISC | node_modules/d3/package.json |
| d3-array | 3.2.5 | 传递 | ISC | node_modules/d3-array/package.json |
| d3-axis | 3.0.1 | 传递 | ISC | node_modules/d3-axis/package.json |
| d3-brush | 3.0.1 | 传递 | ISC | node_modules/d3-brush/package.json |
| d3-chord | 3.0.2 | 传递 | ISC | node_modules/d3-chord/package.json |
| d3-color | 3.1.1 | 传递 | ISC | node_modules/d3-color/package.json |
| d3-contour | 4.0.3 | 传递 | ISC | node_modules/d3-contour/package.json |
| d3-delaunay | 6.0.6 | 传递 | ISC | node_modules/d3-delaunay/package.json |
| d3-dispatch | 3.0.2 | 传递 | ISC | node_modules/d3-dispatch/package.json |
| d3-drag | 3.0.1 | 传递 | ISC | node_modules/d3-drag/package.json |
| d3-dsv | 3.0.2 | 传递 | ISC | node_modules/d3-dsv/package.json |
| d3-ease | 3.0.2 | 传递 | BSD-3-Clause | node_modules/d3-ease/package.json |
| d3-fetch | 3.0.2 | 传递 | ISC | node_modules/d3-fetch/package.json |
| d3-force | 3.0.1 | 传递 | ISC | node_modules/d3-force/package.json |
| d3-format | 3.1.3 | 传递 | ISC | node_modules/d3-format/package.json |
| d3-geo | 3.1.2 | 传递 | ISC | node_modules/d3-geo/package.json |
| d3-hierarchy | 3.1.3 | 传递 | ISC | node_modules/d3-hierarchy/package.json |
| d3-interpolate | 3.0.2 | 传递 | ISC | node_modules/d3-interpolate/package.json |
| d3-path | 3.1.1 | 传递 | ISC | node_modules/d3-path/package.json |
| d3-polygon | 3.0.2 | 传递 | ISC | node_modules/d3-polygon/package.json |
| d3-quadtree | 3.0.2 | 传递 | ISC | node_modules/d3-quadtree/package.json |
| d3-random | 3.0.2 | 传递 | ISC | node_modules/d3-random/package.json |
| d3-sankey | 0.12.3 | 传递 | BSD-3-Clause | node_modules/d3-sankey/package.json |
| d3-array | 2.12.1 | 传递 | BSD-3-Clause | node_modules/d3-sankey/node_modules/d3-array/package.json |
| d3-path | 1.0.9 | 传递 | BSD-3-Clause | node_modules/d3-sankey/node_modules/d3-path/package.json |
| d3-shape | 1.3.7 | 传递 | BSD-3-Clause | node_modules/d3-sankey/node_modules/d3-shape/package.json |
| internmap | 1.0.1 | 传递 | ISC | node_modules/d3-sankey/node_modules/internmap/package.json |
| d3-scale | 4.0.3 | 传递 | ISC | node_modules/d3-scale/package.json |
| d3-scale-chromatic | 3.1.1 | 传递 | ISC | node_modules/d3-scale-chromatic/package.json |
| d3-selection | 3.0.1 | 传递 | ISC | node_modules/d3-selection/package.json |
| d3-shape | 3.2.1 | 传递 | ISC | node_modules/d3-shape/package.json |
| d3-time | 3.1.1 | 传递 | ISC | node_modules/d3-time/package.json |
| d3-time-format | 4.1.1 | 传递 | ISC | node_modules/d3-time-format/package.json |
| d3-timer | 3.0.2 | 传递 | ISC | node_modules/d3-timer/package.json |
| d3-transition | 3.0.2 | 传递 | ISC | node_modules/d3-transition/package.json |
| d3-zoom | 3.0.1 | 传递 | ISC | node_modules/d3-zoom/package.json |
| dagre-d3-es | 7.0.11 | 传递 | MIT | node_modules/dagre-d3-es/package.json |
| dayjs | 1.11.23 | 传递 | MIT | node_modules/dayjs/package.json |
| debug | 4.4.3 | 传递 | MIT | node_modules/debug/package.json |
| decode-named-character-reference | 1.3.0 | 传递 | MIT | node_modules/decode-named-character-reference/package.json |
| delaunator | 5.1.0 | 传递 | ISC | node_modules/delaunator/package.json |
| dequal | 2.0.3 | 传递 | MIT | node_modules/dequal/package.json |
| devlop | 1.1.0 | 传递 | MIT | node_modules/devlop/package.json |
| dompurify | 3.4.17 | 传递 | (MPL-2.0 OR Apache-2.0) | node_modules/dompurify/package.json |
| echarts | 5.6.0 | 直接 | Apache-2.0 | node_modules/echarts/package.json |
| escape-string-regexp | 5.0.0 | 传递 | MIT | node_modules/escape-string-regexp/package.json |
| estree-util-is-identifier-name | 3.0.0 | 传递 | MIT | node_modules/estree-util-is-identifier-name/package.json |
| extend | 3.0.2 | 传递 | MIT | node_modules/extend/package.json |
| hachure-fill | 0.5.2 | 传递 | MIT | node_modules/hachure-fill/package.json |
| hast-util-to-jsx-runtime | 2.3.6 | 传递 | MIT | node_modules/hast-util-to-jsx-runtime/package.json |
| hast-util-whitespace | 3.0.0 | 传递 | MIT | node_modules/hast-util-whitespace/package.json |
| html-url-attributes | 3.0.1 | 传递 | MIT | node_modules/html-url-attributes/package.json |
| iconv-lite | 0.6.3 | 传递 | MIT | node_modules/iconv-lite/package.json |
| import-meta-resolve | 4.2.0 | 传递 | MIT | node_modules/import-meta-resolve/package.json |
| inline-style-parser | 0.2.7 | 传递 | MIT | node_modules/inline-style-parser/package.json |
| internmap | 2.0.3 | 传递 | ISC | node_modules/internmap/package.json |
| is-alphabetical | 2.0.1 | 传递 | MIT | node_modules/is-alphabetical/package.json |
| is-alphanumerical | 2.0.1 | 传递 | MIT | node_modules/is-alphanumerical/package.json |
| is-decimal | 2.0.1 | 传递 | MIT | node_modules/is-decimal/package.json |
| is-hexadecimal | 2.0.1 | 传递 | MIT | node_modules/is-hexadecimal/package.json |
| is-plain-obj | 4.1.0 | 传递 | MIT | node_modules/is-plain-obj/package.json |
| js-tokens | 4.0.0 | 传递 | MIT | node_modules/js-tokens/package.json |
| katex | 0.16.47 | 传递 | MIT | node_modules/katex/package.json |
| commander | 8.3.0 | 传递 | MIT | node_modules/katex/node_modules/commander/package.json |
| khroma | 2.1.0 | 传递 | UNKNOWN | node_modules/khroma/package.json |
| langium | 3.3.1 | 传递 | MIT | node_modules/langium/package.json |
| layout-base | 1.0.2 | 传递 | MIT | node_modules/layout-base/package.json |
| lodash-es | 4.18.1 | 传递 | MIT | node_modules/lodash-es/package.json |
| longest-streak | 3.1.0 | 传递 | MIT | node_modules/longest-streak/package.json |
| loose-envify | 1.4.0 | 传递 | MIT | node_modules/loose-envify/package.json |
| markdown-table | 3.0.4 | 传递 | MIT | node_modules/markdown-table/package.json |
| marked | 16.4.2 | 传递 | MIT | node_modules/marked/package.json |
| mdast-util-find-and-replace | 3.0.3 | 传递 | MIT | node_modules/mdast-util-find-and-replace/package.json |
| mdast-util-from-markdown | 2.1.0 | 传递 | MIT | node_modules/mdast-util-from-markdown/package.json |
| mdast-util-gfm | 3.1.0 | 传递 | MIT | node_modules/mdast-util-gfm/package.json |
| mdast-util-gfm-autolink-literal | 2.0.1 | 传递 | MIT | node_modules/mdast-util-gfm-autolink-literal/package.json |
| mdast-util-gfm-footnote | 2.1.0 | 传递 | MIT | node_modules/mdast-util-gfm-footnote/package.json |
| mdast-util-gfm-strikethrough | 2.0.1 | 传递 | MIT | node_modules/mdast-util-gfm-strikethrough/package.json |
| mdast-util-gfm-table | 2.0.0 | 传递 | MIT | node_modules/mdast-util-gfm-table/package.json |
| mdast-util-gfm-task-list-item | 2.0.0 | 传递 | MIT | node_modules/mdast-util-gfm-task-list-item/package.json |
| mdast-util-mdx-expression | 2.0.1 | 传递 | MIT | node_modules/mdast-util-mdx-expression/package.json |
| mdast-util-mdx-jsx | 3.2.0 | 传递 | MIT | node_modules/mdast-util-mdx-jsx/package.json |
| mdast-util-mdxjs-esm | 2.0.1 | 传递 | MIT | node_modules/mdast-util-mdxjs-esm/package.json |
| mdast-util-phrasing | 4.1.0 | 传递 | MIT | node_modules/mdast-util-phrasing/package.json |
| mdast-util-to-hast | 13.2.1 | 传递 | MIT | node_modules/mdast-util-to-hast/package.json |
| mdast-util-to-markdown | 2.2.0 | 传递 | MIT | node_modules/mdast-util-to-markdown/package.json |
| mdast-util-to-string | 4.0.0 | 传递 | MIT | node_modules/mdast-util-to-string/package.json |
| mermaid | 11.12.0 | 直接 | MIT | node_modules/mermaid/package.json |
| micromark | 4.0.3 | 传递 | MIT | node_modules/micromark/package.json |
| micromark-core-commonmark | 2.0.4 | 传递 | MIT | node_modules/micromark-core-commonmark/package.json |
| micromark-extension-gfm | 3.0.0 | 传递 | MIT | node_modules/micromark-extension-gfm/package.json |
| micromark-extension-gfm-autolink-literal | 2.1.0 | 传递 | MIT | node_modules/micromark-extension-gfm-autolink-literal/package.json |
| micromark-extension-gfm-footnote | 2.1.0 | 传递 | MIT | node_modules/micromark-extension-gfm-footnote/package.json |
| micromark-extension-gfm-strikethrough | 2.1.0 | 传递 | MIT | node_modules/micromark-extension-gfm-strikethrough/package.json |
| micromark-extension-gfm-table | 2.1.2 | 传递 | MIT | node_modules/micromark-extension-gfm-table/package.json |
| micromark-extension-gfm-tagfilter | 2.0.0 | 传递 | MIT | node_modules/micromark-extension-gfm-tagfilter/package.json |
| micromark-extension-gfm-task-list-item | 2.1.0 | 传递 | MIT | node_modules/micromark-extension-gfm-task-list-item/package.json |
| micromark-factory-destination | 2.0.1 | 传递 | MIT | node_modules/micromark-factory-destination/package.json |
| micromark-factory-label | 2.0.1 | 传递 | MIT | node_modules/micromark-factory-label/package.json |
| micromark-factory-space | 2.1.0 | 传递 | MIT | node_modules/micromark-factory-space/package.json |
| micromark-factory-title | 2.0.1 | 传递 | MIT | node_modules/micromark-factory-title/package.json |
| micromark-factory-whitespace | 2.0.1 | 传递 | MIT | node_modules/micromark-factory-whitespace/package.json |
| micromark-util-character | 2.1.1 | 传递 | MIT | node_modules/micromark-util-character/package.json |
| micromark-util-chunked | 2.0.1 | 传递 | MIT | node_modules/micromark-util-chunked/package.json |
| micromark-util-classify-character | 2.0.1 | 传递 | MIT | node_modules/micromark-util-classify-character/package.json |
| micromark-util-combine-extensions | 2.0.1 | 传递 | MIT | node_modules/micromark-util-combine-extensions/package.json |
| micromark-util-decode-numeric-character-reference | 2.0.2 | 传递 | MIT | node_modules/micromark-util-decode-numeric-character-reference/package.json |
| micromark-util-decode-string | 2.0.1 | 传递 | MIT | node_modules/micromark-util-decode-string/package.json |
| micromark-util-edit-map | 1.0.0 | 传递 | MIT | node_modules/micromark-util-edit-map/package.json |
| micromark-util-encode | 2.0.1 | 传递 | MIT | node_modules/micromark-util-encode/package.json |
| micromark-util-html-tag-name | 2.0.1 | 传递 | MIT | node_modules/micromark-util-html-tag-name/package.json |
| micromark-util-normalize-identifier | 2.0.1 | 传递 | MIT | node_modules/micromark-util-normalize-identifier/package.json |
| micromark-util-resolve-all | 2.0.1 | 传递 | MIT | node_modules/micromark-util-resolve-all/package.json |
| micromark-util-sanitize-uri | 2.0.1 | 传递 | MIT | node_modules/micromark-util-sanitize-uri/package.json |
| micromark-util-subtokenize | 2.1.0 | 传递 | MIT | node_modules/micromark-util-subtokenize/package.json |
| micromark-util-symbol | 2.0.1 | 传递 | MIT | node_modules/micromark-util-symbol/package.json |
| micromark-util-types | 2.0.3 | 传递 | MIT | node_modules/micromark-util-types/package.json |
| ms | 2.1.3 | 传递 | MIT | node_modules/ms/package.json |
| package-manager-detector | 1.9.0 | 传递 | MIT | node_modules/package-manager-detector/package.json |
| parse-entities | 4.0.2 | 传递 | MIT | node_modules/parse-entities/package.json |
| @types/unist | 2.0.11 | 传递 | MIT | node_modules/parse-entities/node_modules/@types/unist/package.json |
| path-data-parser | 0.1.0 | 传递 | MIT | node_modules/path-data-parser/package.json |
| points-on-curve | 0.2.0 | 传递 | MIT | node_modules/points-on-curve/package.json |
| points-on-path | 0.2.1 | 传递 | MIT | node_modules/points-on-path/package.json |
| property-information | 7.2.0 | 传递 | MIT | node_modules/property-information/package.json |
| react | 18.3.1 | 直接 | MIT | node_modules/react/package.json |
| react-dom | 18.3.1 | 直接 | MIT | node_modules/react-dom/package.json |
| react-markdown | 9.0.1 | 直接 | MIT | node_modules/react-markdown/package.json |
| remark-gfm | 4.0.0 | 直接 | MIT | node_modules/remark-gfm/package.json |
| remark-parse | 11.0.0 | 传递 | MIT | node_modules/remark-parse/package.json |
| remark-rehype | 11.1.2 | 传递 | MIT | node_modules/remark-rehype/package.json |
| remark-stringify | 11.0.0 | 传递 | MIT | node_modules/remark-stringify/package.json |
| robust-predicates | 3.0.3 | 传递 | Unlicense | node_modules/robust-predicates/package.json |
| roughjs | 4.6.6 | 传递 | MIT | node_modules/roughjs/package.json |
| rw | 1.3.3 | 传递 | BSD-3-Clause | node_modules/rw/package.json |
| safer-buffer | 2.1.2 | 传递 | MIT | node_modules/safer-buffer/package.json |
| scheduler | 0.23.2 | 传递 | MIT | node_modules/scheduler/package.json |
| space-separated-tokens | 2.0.2 | 传递 | MIT | node_modules/space-separated-tokens/package.json |
| stringify-entities | 4.0.4 | 传递 | MIT | node_modules/stringify-entities/package.json |
| style-to-js | 1.1.21 | 传递 | MIT | node_modules/style-to-js/package.json |
| style-to-object | 1.0.14 | 传递 | MIT | node_modules/style-to-object/package.json |
| stylis | 4.4.0 | 传递 | MIT | node_modules/stylis/package.json |
| tinyexec | 1.3.1 | 传递 | MIT | node_modules/tinyexec/package.json |
| trim-lines | 3.0.1 | 传递 | MIT | node_modules/trim-lines/package.json |
| trough | 2.2.0 | 传递 | MIT | node_modules/trough/package.json |
| ts-dedent | 2.3.0 | 传递 | MIT | node_modules/ts-dedent/package.json |
| tslib | 2.3.0 | 传递 | 0BSD | node_modules/tslib/package.json |
| unified | 11.0.5 | 传递 | MIT | node_modules/unified/package.json |
| unist-util-is | 6.0.1 | 传递 | MIT | node_modules/unist-util-is/package.json |
| unist-util-position | 5.0.0 | 传递 | MIT | node_modules/unist-util-position/package.json |
| unist-util-stringify-position | 4.0.0 | 传递 | MIT | node_modules/unist-util-stringify-position/package.json |
| unist-util-visit | 5.1.0 | 传递 | MIT | node_modules/unist-util-visit/package.json |
| unist-util-visit-parents | 6.0.2 | 传递 | MIT | node_modules/unist-util-visit-parents/package.json |
| uuid | 11.1.1 | 传递 | MIT | node_modules/uuid/package.json |
| vfile | 6.0.3 | 传递 | MIT | node_modules/vfile/package.json |
| vfile-message | 4.0.3 | 传递 | MIT | node_modules/vfile-message/package.json |
| vscode-jsonrpc | 8.2.0 | 传递 | MIT | node_modules/vscode-jsonrpc/package.json |
| vscode-languageserver | 9.0.1 | 传递 | MIT | node_modules/vscode-languageserver/package.json |
| vscode-languageserver-protocol | 3.17.5 | 传递 | MIT | node_modules/vscode-languageserver-protocol/package.json |
| vscode-languageserver-textdocument | 1.0.16 | 传递 | MIT | node_modules/vscode-languageserver-textdocument/package.json |
| vscode-languageserver-types | 3.17.5 | 传递 | MIT | node_modules/vscode-languageserver-types/package.json |
| vscode-uri | 3.0.8 | 传递 | MIT | node_modules/vscode-uri/package.json |
| zrender | 5.6.1 | 传递 | BSD-3-Clause | node_modules/zrender/package.json |
| zwitch | 2.0.4 | 传递 | MIT | node_modules/zwitch/package.json |

## 复核与重建

在已安装源码依赖、执行过 npm ci 的源码根目录运行：

```sh
.venv/bin/python mars-deploy/build/license_inventory.py --output THIRD_PARTY_LICENSES.md
```

PyMuPDF 的 AGPL 或商业授权选择见[上游许可页](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)。
仓库 MIT 声明不改变第三方条款；发布者须确定分发范围及非宽松依赖的处理方式。
