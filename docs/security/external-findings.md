# Findings this repo cannot close

> Two open findings point at a host we do not own. Neither can be closed by any
> change to our code, so instead of ageing in a tracker nobody outside the repo
> reads, the evidence and the ask live here, in the repo they were found from.

| Finding | Severity | Status | Owner of the fix |
|---|---|---|---|
| `F-39887462` | high | open | endpoint operator (below) |
| `F-4ad7ae67` | low | open | endpoint operator (below) |

## Who owns what

| Surface | Owner | What this repo can do about it |
|---|---|---|
| Client-side key handling (`coworker/providers/registry.py`) | us | Already correct — see below |
| TLS trust for the endpoint (`coworker/net_trust.py`) | us | Fixed in the 2026-11-22 change |
| `Authorization` enforcement on `/v1/*` | **endpoint operator** | Nothing. Escalate. |
| `/docs`, `/openapi.json`, `/version`, `/load` | **endpoint operator** | Nothing. Escalate. |

The endpoint is the internal vLLM gateway `deepseek.example.com:8443`
(nginx in front of vLLM 0.26.0). The host is named in our own source,
`coworker/net_trust.py`, because our TLS handling was built around its private CA —
not because we run it.

## `F-39887462` (high) — `/v1/*` accepts any caller, with or without a key

### What was measured

Measured 2026-11-21 from a workstation on the same segment.

| Request | Result |
|---|---|
| `POST /v1/chat/completions` with **no** `Authorization` header | **200**, real inference |
| `POST /v1/chat/completions` with an **arbitrary fake** `Bearer` value | **200**, real inference |
| `GET /v1/models` unauthenticated | **200**, model list |

Sending a wrong key and getting a real completion back is the part that matters: it
proves the header is **ignored**, not merely that it is optional. There is no key to
rotate, so legitimate and illegitimate use are indistinguishable after the fact.

### Impact

Anyone on `10.20.98.0/24` can consume an 8-GPU tensor-parallel inference budget, use
the model as an exfiltration channel, or inject content into an agent context that is
fed by this endpoint.

### Why raising it is still our job

Our client **already refuses to call the endpoint without a key**
(`coworker/providers/registry.py`, the `if not api_key: raise RuntimeError(...)` guard
in the OpenAI-compatible provider builder). So the endpoint being keyless buys this
application nothing — it only helps callers who are not us. Turning auth on is a pure
win for us and costs us zero: we would start sending a key we already configure.

That asymmetry is the whole argument. It is worth stating plainly because "internal
endpoint, low risk" is the reason it stayed open in the first place.

### The ask

1. **Require an `Authorization` header on `/v1/*`.** vLLM's OpenAI-compatible server
   has its own key flag (`--api-key`, env `VLLM_API_KEY`) — *confirm it against the
   0.26.0 build actually deployed*, since this was not verifiable from our network.
   If that build lacks it, nginx `auth_request` on `/v1/` in front of the upstream is
   an equivalent fix.
2. **Close the reconnaissance routes** (next finding).
3. **If this runs as a Windows service under LocalSystem**, the LocalSystem API-key
   env-var path is disabled by default and a configured key may be silently ignored.
   A key present in the environment is not evidence of protection. Only the probe below
   answers the question.

### How to verify the fix

The fix is real when this returns **401** or **403**, not when a key exists in some
config file:

```
curl -s -o /dev/null -w '%{http_code}\n' \
  -X POST https://deepseek.example.com:8443/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"x","messages":[{"role":"user","content":"hi"}]}'
```

Any refusal status that arrives before the model is reached is sufficient — the point
is that it is refused at the edge.

## `F-4ad7ae67` (low) — the reconnaissance surface

`GET /docs`, `/openapi.json`, `/version` and `/load` all answer without auth.
`/load` leaks live load and queue metrics; `/openapi.json` publishes the complete route
table and parameter schema, which removes the discovery step from any attack. Low on
its own — it is the reconnaissance half of the finding above, and closing it is step 2
of the same ask.

## Status, and what would change it

- **Status: open.** Not verifiable from this repository, and this audit has no access
  to the host. It stays open until someone with access confirms the refusal status.
- **Not re-measured since 2026-11-21.** On 2026-11-29 a probe from this workspace timed
  out at connect for all three routes. That is an observation about *our* egress path,
  not about the endpoint: it neither confirms nor denies the finding, and nothing in
  this page has been relaxed because of it. Re-run the probe from the segment itself.
- **Escalation trigger:** if the endpoint is reachable from outside `10.20.98.0/24`,
  this stops being internal hygiene and becomes internet-exposed unauthenticated
  inference. Only the operator can answer that, which is why it is asked here rather
  than assumed either way.

## What this page does not claim

- **It does not claim the fix is done or verified.** Nothing here was re-tested after
  2026-11-21.
- **It does not establish internet reachability**, in either direction.
- **It contains no credentials.** The hostname, port and segment are the ones already
  recorded in the finding and in `coworker/net_trust.py`.
