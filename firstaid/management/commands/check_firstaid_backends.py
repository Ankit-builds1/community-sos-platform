"""Compare live pgvector rankings with the local NumPy index on recorded queries."""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from firstaid import vectorstore
from firstaid.assistant import MIN_SCORE


class Command(BaseCommand):
    help = "Compare top-ranked guides for the saved raw and rewritten evaluation queries."

    def handle(self, *args, **options):
        directory = Path(vectorstore.__file__).parent / "eval" / "results"
        for mode in ("raw", "rewrite"):
            cases = json.loads((directory / f"{mode}.json").read_text(encoding="utf-8"))
            hits = 0
            for case in cases:
                query = case["query"] or case["question"]
                top = {}
                for backend in ("numpy", "pgvector"):
                    hit = vectorstore.search(query, backend=backend)[0]
                    declined = case["query"] is None and hit["score"] < MIN_SCORE
                    top[backend] = None if declined else hit["doc"]
                if top["pgvector"] != top["numpy"]:
                    raise CommandError(f"{mode} case {case['id']} top guide differs")
                hits += top["pgvector"] == case["gold"]
            self.stdout.write(f"{mode}: {len(cases)} matching top guides, {hits} correct")
