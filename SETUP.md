# Getting it running

## You need
- **Docker Desktop** (Windows, macOS or Linux), running.
  - Give it at least 4 GB of memory and 10 GB of free disk.
  - The image is about 2 GB.
- Internet access for the first build. It downloads Python and Node packages and takes about 5 to 15 minutes; later starts take seconds.
- Ports **8100**, **8000** and **8200** free.

No API keys are needed. Without keys the copilot runs in a clearly labelled offline mode, and everything else is real.

## Start it (Windows PowerShell, Command Prompt, or a macOS/Linux terminal)
```bash
cd g1-banking-copilot
docker compose up --build -d
```
Wait until this returns `"status":"ok"` (about 30 s after the build finishes):
```bash
curl http://localhost:8100/api/health
```
On Windows you can open the address in a browser instead.

Then open **http://localhost:8100** and sign in:

| User | Role | Password |
|---|---|---|
| `uw-01` | Underwriter (can approve, reject, send back) | `demo123` |
| `analyst-01` | Analyst (runs the copilot, uploads documents) | `demo123` |
| `compliance-01` | Compliance (read-only, masked data) | `demo123` |

Try it: open **LN-2026-0018** in the queue, click **Run copilot**, then **Approve**.

The demo script is in [docs/demo.md](docs/demo.md), and a recorded walkthrough is in `docs/G1_Banking_Demo.mp4`.

Also running: the mock bank APIs at http://localhost:8000/docs and the policy RAG at http://localhost:8200/docs.

## Everyday commands
| What | Command |
|---|---|
| Stop | `docker compose down` |
| Start again (keeps data) | `docker compose up -d` |
| Fresh demo (wipes all cases and decisions) | `docker compose down -v` then `docker compose up -d` |
| Logs | `docker compose logs -f` |
| Command-line tool inside the container | `docker compose exec copilot loan --help` |
| Compliance curveball check | `docker compose exec copilot loan curveball LN-2026-0045` |

On macOS or Linux with `make`, the shortcuts are `make up`, `make down` and `make demo-reset`.

## Optional: real LLM and embeddings
1. Copy `.env.example` to `.env` and fill in the Azure OpenAI values: endpoint, key, chat deployment, and optionally an embedding deployment of `text-embedding-3-small`.
2. Run `docker compose up -d --force-recreate`.

Never commit or share `.env`.

## If something goes wrong
| Symptom | Fix |
|---|---|
| `port is already allocated` | Something else uses 8100, 8000 or 8200. Stop it, or change the left-hand ports in `docker-compose.yml` (e.g. `"9100:8100"`) |
| Build fails downloading packages, with certificate or EOF errors | You are behind a corporate proxy that inspects TLS (e.g. Zscaler). Save your company's root certificate as a `.crt` file in `docker/certs/` and build again |
| Page loads but the queue is empty | Wait 30 s (the services start in order), then refresh. Check `docker compose logs` |
| Sign-in fails | Use the user ids exactly as above; the password is `demo123` |
| Strange state after experimenting | Fresh demo: `docker compose down -v`, then `docker compose up -d` |

## Without Docker (developers)
You need Python 3.12 with [uv](https://docs.astral.sh/uv/) and Node 22.12 or later.
- Install with `uv sync`, then `cd services/workbench/frontend && npm ci && npm run build`.
- Run with `make dev` (macOS/Linux). On Windows, run the three `uvicorn` commands from `docker/start.sh` in three terminals, with `PYTHONPATH=src;services/policy_rag`.
- Tests: `make test`. Evaluation: `make eval`.
