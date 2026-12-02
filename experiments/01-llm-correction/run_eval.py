"""Compare local LLMs (via Ollama) on French error detection, correction, and concept tagging.

    uv run python 01-llm-correction/run_eval.py --models qwen3:4b qwen3:8b
    uv run python 01-llm-correction/run_eval.py --models qwen3:8b --think --limit 5
    uv run python 01-llm-correction/run_eval.py --rescore 01-llm-correction/results/*.jsonl

Uses only the standard library, so no `uv sync` group is needed. Ollama must be running.
"""

import argparse
import json
import re
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
OLLAMA_URL = "http://localhost:11434/api/chat"
TIMEOUT_S = 900  # per request; a timeout is recorded as a failed row
CONCEPTS = json.loads((HERE / "concepts.json").read_text())
CONCEPT_NAMES = [c["name"] for c in CONCEPTS]

SYSTEM_PROMPT_TEMPLATE = """You are a careful French teacher checking one sentence written by a learner.

- has_error: true only if the sentence contains a real grammatical or spelling error in standard French. Style preferences are NOT errors.
- corrected: the learner's sentence with ONLY the wrong words fixed. Keep every other word, in the same order. Do not rephrase, shorten, reorder, or replace words with pronouns, even if the result would also be correct French. If there is no error, copy the sentence exactly.
- errors: one entry per error with the original fragment, its correction, one concept tag from the list below{explain_prompt}.

Concept tags:
""" + "\n".join(f"- {c['name']}: {c['description']}" for c in CONCEPTS)

# Ollama's structured outputs constrain decoding to this schema.
SCHEMA = {
    "type": "object",
    "properties": {
        "has_error": {"type": "boolean"},
        "corrected": {
            "type": "string",
            "description": "The learner's sentence with only the wrong words fixed; all other words unchanged.",
        },
        "errors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "original": {"type": "string"},
                    "correction": {"type": "string"},
                    "concept": {"type": "string", "enum": CONCEPT_NAMES},
                    "explanation": {"type": "string"},
                },
                "required": ["original", "correction", "concept", "explanation"],
            },
        },
    },
    "required": ["has_error", "corrected", "errors"],
}


def build_prompt(explain: bool) -> str:
    return SYSTEM_PROMPT_TEMPLATE.replace(
        "{explain_prompt}", ", and a one-sentence explanation in English" if explain else ""
    )


def build_schema(explain: bool) -> dict:
    """Without explanations the model emits far fewer tokens, which matters on CPU."""
    if explain:
        return SCHEMA
    item = SCHEMA["properties"]["errors"]["items"]
    props = {k: v for k, v in item["properties"].items() if k != "explanation"}
    required = [k for k in item["required"] if k != "explanation"]
    items = {**item, "properties": props, "required": required}
    return {**SCHEMA, "properties": {**SCHEMA["properties"], "errors": {"type": "array", "items": items}}}


def chat(model: str, sentence: str, think: bool, explain: bool, options: dict | None = None) -> tuple[dict, bool]:
    """Return (response, think_applied). think_applied is False if the model rejected the flag."""
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": build_prompt(explain)},
            {"role": "user", "content": sentence},
        ],
        "format": build_schema(explain),
        "stream": False,
        "think": think,
        "options": {"temperature": 0, "num_predict": 2048, **(options or {})},
    }
    try:
        return _post(body), think
    except urllib.error.HTTPError as e:
        # Models without a thinking mode reject the "think" field.
        if e.code == 400 and "think" in e.read().decode():
            del body["think"]
            return _post(body), False
        raise


def _post(body: dict) -> dict:
    req = urllib.request.Request(
        OLLAMA_URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        return json.load(resp)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).replace("’", "'")
    return re.sub(r"\s+", " ", text).strip()


def concepts_match(gold: dict, pred: dict, lenient: bool) -> bool | None:
    """True if every expected tag was predicted. None for correct sentences, which have no tags to find.

    With `lenient`, a tag listed in the sentence's `also_accept` counts in place of the expected one.
    """
    if not gold["has_error"]:
        return None
    predicted = {e["concept"] for e in pred["errors"]}
    also = gold.get("also_accept", {}) if lenient else {}
    return all(predicted & {c, *also.get(c, [])} for c in gold["concepts"])


def grade(gold: dict, pred: dict, text: str) -> dict:
    # Models sometimes set has_error inconsistently with `corrected`, so derive detection from the text itself.
    pred = {**pred, "has_error": normalize(pred["corrected"]) != normalize(text)}
    return {
        "detect_ok": pred["has_error"] == gold["has_error"],
        "false_positive": pred["has_error"] and not gold["has_error"],
        "missed": gold["has_error"] and not pred["has_error"],
        "fix_exact": normalize(pred["corrected"]) == normalize(gold["corrected"]),
        "concept_ok": concepts_match(gold, pred, lenient=False),
        "concept_ok_lenient": concepts_match(gold, pred, lenient=True),
    }


def parse_pred(resp: dict) -> dict | None:
    """Return the parsed prediction, or None if the output was cut off at the token cap or is not valid JSON."""
    if resp.get("done_reason") == "length":
        return None
    try:
        pred = json.loads(resp["message"]["content"])
        pred["corrected"], pred["errors"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    return pred


def failed_metrics(gold: dict) -> dict:
    return {
        "detect_ok": False,
        "false_positive": False,
        "missed": gold["has_error"],
        "fix_exact": False,
        "concept_ok": False if gold["has_error"] else None,
        "concept_ok_lenient": False if gold["has_error"] else None,
    }


def summarize(model: str, rows: list[dict]) -> dict:
    n_err = sum(r["gold"]["has_error"] for r in rows)
    n_ok = len(rows) - n_err
    concept_rows = [r for r in rows if r["metrics"]["concept_ok"] is not None]
    return {
        "model": model,
        "n": len(rows),
        "detect_acc": sum(r["metrics"]["detect_ok"] for r in rows) / len(rows),
        "false_pos": f"{sum(r['metrics']['false_positive'] for r in rows)}/{n_ok}",
        "missed": f"{sum(r['metrics']['missed'] for r in rows)}/{n_err}",
        "fix_exact": sum(r["metrics"]["fix_exact"] for r in rows) / len(rows),
        "concept_recall": (
            sum(r["metrics"]["concept_ok"] for r in concept_rows) / len(concept_rows) if concept_rows else 0
        ),
        "concept_lenient": (
            sum(r["metrics"]["concept_ok_lenient"] for r in concept_rows) / len(concept_rows) if concept_rows else 0
        ),
        "sec/sent": sum(r["latency_s"] for r in rows) / len(rows),
        "tok/s": sum(r["tok_per_s"] for r in rows) / len(rows),
    }


def print_table(summaries: list[dict]) -> None:
    cols = list(summaries[0])
    fmt = lambda v: f"{v:.2f}" if isinstance(v, float) else str(v)
    widths = [max(len(c), *(len(fmt(s[c])) for s in summaries)) for c in cols]
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    for s in summaries:
        print("  ".join(fmt(s[c]).ljust(w) for c, w in zip(cols, widths)))


def rescore(paths: list[Path], gold_by_id: dict[str, dict]) -> None:
    """Grade saved outputs again with the current gold data, without calling a model. Files are not changed."""
    for path in paths:
        groups: dict[str, list[dict]] = {}
        skipped = 0
        for line in path.read_text().splitlines():
            row = json.loads(line)
            gold = gold_by_id.get(row.get("gold", {}).get("id"))
            if gold is None:  # e.g. contention.py output, or a sentence that isn't in --data
                skipped += 1
                continue
            if row.get("truncated"):
                metrics = failed_metrics(gold)
            else:
                metrics = grade(gold, row["pred"], gold["text"])
            label = f"{row['model']} think={row['think']} explain={row.get('explain', True)}"
            groups.setdefault(label, []).append({**row, "gold": gold, "metrics": metrics})
        print(f"\n{path}")
        if skipped:
            print(f"Skipped {skipped} rows with no matching test sentence.")
        if groups:
            print_table([summarize(label, rows) for label, rows in groups.items()])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=["qwen3:4b"])
    ap.add_argument("--data", type=Path, default=HERE / "test_sentences.jsonl")
    ap.add_argument("--think", action="store_true", help="enable thinking mode (slower, maybe more accurate)")
    ap.add_argument("--no-explain", action="store_true", help="omit the explanation field (shorter output, faster)")
    ap.add_argument("--limit", type=int, help="only run the first N sentences")
    ap.add_argument("--rescore", type=Path, nargs="+", metavar="FILE", help="re-grade saved result files and exit")
    args = ap.parse_args()

    gold_rows = [json.loads(line) for line in args.data.read_text().splitlines() if line.strip()]
    if args.rescore:
        rescore(args.rescore, {g["id"]: g for g in gold_rows})
        return
    gold_rows = gold_rows[: args.limit]
    out_path = HERE / "results" / f"{datetime.now():%Y%m%d-%H%M%S}.jsonl"

    summaries = []
    with out_path.open("w") as out:
        for model in args.models:
            print(f"\n=== {model} (think={args.think}, explain={not args.no_explain}) ===")
            rows = []
            warned = False
            for gold in gold_rows:
                try:
                    resp, think_applied = chat(model, gold["text"], args.think, not args.no_explain)
                except TimeoutError:
                    # Counted as a failed row below, same as a truncated response.
                    resp, think_applied = {"done_reason": "length", "total_duration": TIMEOUT_S * 1e9}, args.think
                if args.think and not think_applied and not warned:
                    print(f"WARNING: {model} has no thinking mode; running WITHOUT thinking.")
                    warned = True
                pred = parse_pred(resp)
                truncated = pred is None
                if truncated:
                    # Hit the token cap (e.g. endless thinking) or invalid JSON: count as a failure and keep going.
                    pred = {"has_error": False, "corrected": "", "errors": []}
                    metrics = failed_metrics(gold)
                else:
                    metrics = grade(gold, pred, gold["text"])
                row = {
                    "model": model,
                    "think": think_applied,
                    "think_requested": args.think,
                    "explain": not args.no_explain,
                    "gold": gold,
                    "pred": pred,
                    "metrics": metrics,
                    "truncated": truncated,
                    "latency_s": resp["total_duration"] / 1e9,
                    "tok_per_s": resp["eval_count"] / (resp["eval_duration"] / 1e9)
                    if resp.get("eval_duration")
                    else 0.0,
                }
                rows.append(row)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                out.flush()

                if truncated:
                    print(f"TR {gold['id']}  {gold['text']}  (truncated or invalid JSON; counted as failed)")
                    continue
                mark = "ok " if metrics["detect_ok"] and metrics["fix_exact"] else "XX "
                print(f"{mark}{gold['id']}  {gold['text']}")
                if mark == "XX ":
                    print(f"     expected: {gold['corrected']}")
                    print(f"     got:      {pred['corrected']}  {[e['concept'] for e in pred['errors']]}")
            summaries.append(summarize(model, rows))

    print()
    print_table(summaries)
    print(f"\nFull outputs (incl. explanations): {out_path}")


if __name__ == "__main__":
    main()
