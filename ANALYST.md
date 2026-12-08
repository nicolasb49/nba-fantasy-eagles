# Fantasy Analyst

Select **Fantasy Analyst** in the dashboard after the league has been synced. Ask about roster roles, injuries, 7- and 14-day projections, add/drop advice, streaming, matchup odds, trades, or the verified playoff calendar. The chat can use earlier turns to resolve a follow-up such as “What if he misses the next game?”

## Local setup

Start [Ollama](https://docs.ollama.com/macos) in local-only mode and pull the default tool-capable [Qwen3 4B model](https://ollama.com/library/qwen3:4b-instruct). Its download is about 2.5 GB.

```sh
OLLAMA_NO_CLOUD=1 ollama serve
```

In another terminal, with the app's Python environment active:

```sh
ollama pull qwen3:4b-instruct
python app.py
```

If the Ollama desktop app already runs the server, enable its local-only setting or set `OLLAMA_NO_CLOUD=1` for that server. A tool-capable local model can be selected with `FANTASY_ANALYST_MODEL`. Set `FANTASY_ANALYST_URL` to change the loopback server address from `http://127.0.0.1:11434`. [Ollama local-only configuration](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features)

If this checkout has a verified runtime in its ignored data directory, you can start that copy from the repository root.

```sh
OLLAMA_NO_CLOUD=1 OLLAMA_MODELS="$PWD/data/ollama-runtime/models" ./data/ollama-runtime/ollama serve
```

## Optional hosted model

Providers that implement the OpenAI Chat Completions tool protocol can be configured at server startup. Export these values in the dashboard process environment:

| Variable | Value |
| --- | --- |
| `FANTASY_ANALYST_PROVIDER` | `external` |
| `FANTASY_ANALYST_MODEL` | Your provider's tool-capable model ID |
| `FANTASY_ANALYST_URL` | HTTPS API base, such as `https://api.openai.com/v1` |
| `FANTASY_ANALYST_API_KEY` | The provider credential, supplied privately when required |

The analyst view names the configured destination and asks for session consent before using it. A hosted provider receives the current question, bounded conversation context and the evidence retrieved for that request. ESPN cookies stay with the ESPN reader. The provider API key is sent only in the configured provider's authorization header. Chat history is session-local and can be cleared from the view. [Chat Completions protocol](https://developers.openai.com/api/reference/resources/chat)

## Ask and compare

| Question | Existing evidence or computation |
| --- | --- |
| “What's on my roster and who's injured?” | Latest ESPN roster snapshot and injury designations |
| “What's Cade Cunningham's forecast? What if he misses the next game?” | Points, scheduled games, 80% interval, next-game availability and the existing missed-game projection |
| “How does a player perform with and without a particular teammate?” | Validated shared-court minutes and team scoring plus league-scored whole-game comparisons, with sample sizes and a source link |
| “How did CHI rotate in competitive closing situations this week?” | Validated team minutes, most-used five and substitution pairs by team abbreviation, date, game or game situation |
| “Which injuries on my roster are disputed?” | The injury board's published report, fantasy designation, timestamps, conflict flags and supported availability |
| “Which available players benefit from confirmed absences?” | The Players to Watch ranking, next-game lifts, modeled duration, substitution evidence and shared Add, Hold or Watch decision |
| “Which add/drop swap is recommended and why?” | Ranked moves, injury or role risks, schedule and projected gains |
| “Use at most one acquisition, keep Derrick White, and wait until tomorrow.” | Streaming solver with live acquisition limits, roster protections, lineup locks and the requested timing |
| “What if I send this player and receive that player?” | Trade lineup matching for both teams, replacement pickups, required cuts, stress and upside |
| “When are the playoffs, and who's worth holding?” | Verified fantasy windows, projected starter points, priority holds and NBA schedule grades |

The model selects allowlisted tools and evidence cards. Python validates the typed tool arguments and renders the cards, including actual figures, dates, source labels and caveats. Missing data, stale inputs, ambiguous names and infeasible scenarios are surfaced in the chat. The app supplies all quantitative claims from its reports and analytical tools. [Ollama tool calling](https://docs.ollama.com/capabilities/tool-calling)

Streaming scenarios use a fresh, read-only ESPN budget and scoring-period check with the current local forecast. They support acquisition caps, a required target inside the shortlist, holds, exclusions, wait/act timing and conditional waivers. **Refresh all analysis** updates the saved streaming and matchup reports. New trade scenarios require current roster and valuation inputs. All chat tools are advisory and use the application's existing statistical models and optimizers.

## Verify

```sh
.venv/bin/python -m unittest discover -s tests -v
```

The test suite checks native and hosted tool-call formats, argument validation, denial of unregistered actions, unknown citations, multi-turn context, stale evidence, and parity with the streaming and trade solvers on controlled scenarios.

On December 5, 2026, Ollama with `qwen3:4b-instruct` passed seven end-to-end dashboard checks against the local league data. The cases covered the roster, injury and availability, an injury follow-up, add/drop advice, a zero-acquisition streaming scenario, a two-sided trade and the playoff calendar. Warm responses in this sample took roughly two to five seconds. The streaming case checked ESPN's current limits and preserved the zero-add budget. A separate dashboard check verified the hosted consent gate, and protocol tests exercised the hosted request and tool-result format with a test transport.
