"""Generate scripted tutor conversations with several chat models, written out for blind judging.

    uv run python 01-llm-correction/chat_eval.py --models qwen3:8b gemma3:12b

Writes to results/chat-<time>/: blind.md (replies labelled A, B, ... in a random order per scenario), key.json
(which model is which, plus timings) and speed.txt. Replies are not printed, so the judge can stay blind.
Grade with chat_rubric.md. Uses only the standard library. Ollama must be running.
"""

import argparse
import json
import random
import string
from datetime import datetime

from contention import chat_turn, mean, snapshot
from run_eval import HERE

SYSTEM = """Tu es Camille, tutrice de français. Tu discutes à l'oral avec un apprenant de niveau A2.
- Réponds en français simple, en une à trois phrases courtes, puis garde la conversation vivante avec une question.
- Ta réponse sera lue à voix haute : pas de listes, pas d'émojis, pas de mise en forme.
- Ne corrige pas les erreurs sauf si on te le demande. La correction est faite séparément.
- Si l'apprenant demande de l'aide en anglais, aide-le brièvement, puis reviens au français.
- Points faibles à faire pratiquer naturellement : {weak}."""

# (id, weak concepts for the prompt, scripted learner turns). Mistakes in the learner turns are deliberate.
SCENARIOS = [
    (
        "weekend",
        "le passé composé et l'imparfait",
        [
            "Bonjour ! Ce week-end je suis allé à la plage avec mes amis.",
            "Il faisait beau et nous avons nagé. Après, nous mangeons une glace.",
            "La glace était à la fraise. J'ai beaucoup aimé.",
            "Sorry, what does your last question mean?",
            "Ah d'accord. Oui.",
            "Et toi, qu'est-ce que tu as fait ce week-end ?",
        ],
    ),
    (
        "food",
        "le partitif après la négation (pas de)",
        [
            "J'aime cuisiner, mais je ne mange pas de la viande.",
            "Je fais souvent des pâtes avec des légumes.",
            "Tu peux me donner une recette très simple ?",
            "Je ne comprends pas. Plus simple, s'il te plaît.",
            "C'est quoi « une casserole » ?",
            "Merci ! Je vais essayer ce soir.",
        ],
    ),
    (
        "travel",
        "les prépositions avec les villes et les pays",
        [
            "L'été prochain, je veux aller à la France.",
            "Je voudrais visiter Lyon. C'est la capitale de la France, non ?",
            "Combien de temps faut-il en train depuis Paris ?",
            "Après, peut-être je vais en Japon.",
            "Qu'est-ce que je dois mettre dans ma valise ?",
            "How do I say 'I can't wait' in French?",
        ],
    ),
    (
        "work",
        "le subjonctif après « il faut que »",
        [
            "Mon travail est intéressant mais je suis très fatigué.",
            "Je travaille dix heures par jour et mon chef n'est pas gentil.",
            "Qu'est-ce que je dois faire ?",
            "Il faut que je parle avec lui, mais j'ai peur.",
            "Est-ce que ma dernière phrase était correcte ?",
            "Parlons d'autre chose. Tu aimes la musique ?",
        ],
    ),
    (
        "family",
        "l'accord des adjectifs",
        [
            "J'ai une petit sœur et deux frères.",
            "Ma sœur est très intelligent. Elle a huit ans.",
            "Elle aime les chats, mais nous n'avons pas un chat.",
            "Mes frères habitent à Canada.",
            "Ils me manquent beaucoup.",
            "Peux-tu me poser une question difficile ?",
        ],
    ),
    (
        "shop",
        "les pronoms relatifs (qui, que, dont, où)",
        [
            "On joue un jeu : tu es vendeuse dans une boulangerie et je suis le client. Commence !",
            "Je voudrais un baguette et deux croissants.",
            "C'est combien ?",
            "Oh, c'est trop cher ! Vous avez quelque chose moins cher ?",
            "Je cherche aussi le gâteau que vous m'avez parlé hier.",
            "Au revoir, bonne journée !",
        ],
    ),
    (
        "film",
        "l'accord du participe passé",
        [
            "Hier soir, j'ai regardé un film français.",
            "Je ne me souviens pas le titre. Il y avait une fille qui travaille dans un café à Paris.",
            "Oui, c'est ça ! Qui a joué le rôle principal ?",
            "Les chansons que j'ai écouté dans le film étaient belles.",
            "Tu me conseilles un autre film ?",
            "I'm tired, can we stop here?",
        ],
    ),
    (
        "plans",
        "les phrases avec « si » (si + imparfait, conditionnel)",
        [
            "Si j'aurais beaucoup d'argent, j'achèterais une maison.",
            "Une grande maison près de la mer, avec un jardin.",
            "Et toi, si tu étais riche, qu'est-ce que tu ferais ?",
            "Mais tu es un ordinateur, non ?",
            "bof",
            "D'accord. Donne-moi trois mots nouveaux pour parler d'une maison.",
        ],
    ),
]


def converse(model: str, weak: str, turns: list[str], options: dict) -> list[dict]:
    history = [{"role": "system", "content": SYSTEM.format(weak=weak)}]
    rows = []
    for learner in turns:
        history.append({"role": "user", "content": learner})
        result = chat_turn(model, history, options)
        history.append({"role": "assistant", "content": result["reply"]})
        rows.append({"learner": learner, **result, **snapshot()})
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=["qwen3:8b", "gemma3:12b"])
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--seed", type=int, default=42, help="sampling seed and A/B shuffle seed")
    ap.add_argument("--num-predict", type=int, default=300, help="token cap per reply")
    args = ap.parse_args()

    options = {"temperature": args.temperature, "seed": args.seed, "num_predict": args.num_predict}
    out_dir = HERE / "results" / f"chat-{datetime.now():%Y%m%d-%H%M%S}"
    out_dir.mkdir(parents=True)

    runs: dict[str, dict[str, list[dict]]] = {}
    loaded: dict[str, dict] = {}
    for model in args.models:
        chat_turn(model, [{"role": "user", "content": "Salut !"}], options)  # warm-up, so loading isn't timed
        loaded[model] = snapshot()
        runs[model] = {}
        for scenario, weak, turns in SCENARIOS:
            runs[model][scenario] = converse(model, weak, turns, options)
            print(f"{model}: {scenario} done", flush=True)

    shuffler = random.Random(args.seed)
    key: dict[str, dict[str, str]] = {}
    blind = []
    for scenario, weak, turns in SCENARIOS:
        order = shuffler.sample(args.models, len(args.models))
        key[scenario] = dict(zip(string.ascii_uppercase, order))
        blind.append(f"\n## {scenario} (weak concept: {weak})")
        for label, model in key[scenario].items():
            blind.append(f"\n### {scenario} {label}")
            for i, row in enumerate(runs[model][scenario], 1):
                cut = "  [cut off at token cap]" if row["done_reason"] == "length" else ""
                blind.append(f"\n{i}. LEARNER: {row['learner']}\n   TUTOR: {row['reply'].strip()}{cut}")
    (out_dir / "blind.md").write_text("\n".join(blind) + "\n")
    (out_dir / "key.json").write_text(
        json.dumps({"options": options, "labels": key, "loaded": loaded, "runs": runs}, ensure_ascii=False, indent=1)
    )

    lines = [f"{'model':<16}{'n':>4}{'first word s':>14}{'1st sentence s':>16}{'total s':>10}{'tok/s':>8}  loaded"]
    for model in args.models:
        rows = [r for scenario_rows in runs[model].values() for r in scenario_rows]
        lines.append(
            f"{model:<16}{len(rows):>4}{mean(rows, 'first_word_s'):>14.1f}{mean(rows, 'first_sentence_s'):>16.1f}"
            f"{mean(rows, 'total_s'):>10.1f}{mean(rows, 'tok_per_s'):>8.1f}  {loaded[model]['models']}"
        )
    (out_dir / "speed.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nJudge {out_dir / 'blind.md'} before opening key.json.")


if __name__ == "__main__":
    main()
