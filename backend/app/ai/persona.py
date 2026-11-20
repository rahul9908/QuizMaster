"""The three quizmasters (user-approved). Personas shape tone only: they never touch
questions, options or hints, and their lines never mention an answer."""
import os

from .models import PersonaLines

PERSONAS = [
    {"id": "archivist", "name": "The Archivist",
     "tagline": "A theatrical librarian who treats every document as a sacred tome."},
    {"id": "quizbeard", "name": "Captain Quizbeard",
     "tagline": "A pirate quiz-show host hunting treasure in your document."},
    {"id": "deadpan", "name": "Professor Deadpan",
     "tagline": "A dry, unimpressed lecturer. Praise must be earned."},
]
DEFAULT_PERSONA = "deadpan"
PERSONA_IDS = [p["id"] for p in PERSONAS]

# Voice briefs sent to the model (live mode) to write quiz-specific lines.
VOICES = {
    "archivist": "The Archivist: a theatrical, hushed-then-grand librarian. Treats the document as a sacred tome "
                 "from the stacks, speaks of scrolls, ink, shelves and candlelight. Warm, dramatic, never mean.",
    "quizbeard": "Captain Quizbeard: a booming pirate quiz-show host. The document is a treasure map, right answers "
                 "are gold doubloons, wrong ones send you to the brig. Pirate slang, playful, family-friendly.",
    "deadpan": "Professor Deadpan: a dry, unimpressed university lecturer. Short, flat sentences, understated wit. "
               "Praise is rare and grudging; mistakes get mild, weary disappointment. Never cruel.",
}

# Handwritten pools used in stub mode and as fallback when model-written lines fail validation.
# "{title}" is filled with the quiz title.
STUB_LINES = {
    "archivist": {
        "intro": "Hush now, seeker. I have drawn \"{title}\" from the deepest stacks. Its pages have waited for you. "
                 "Read the citations, mind the margins, and let us begin.",
        "correct": [
            "Splendid! The tome itself would applaud, if tomes could applaud.",
            "Exactly so. You read the ink as it was meant to be read.",
            "Correct! I shall record this in the great ledger of the library.",
            "Ah, a true scholar of the stacks. The candles burn brighter.",
            "Precisely. The binding creaks with approval.",
            "Right you are. Even the dust motes are impressed.",
        ],
        "incorrect": [
            "Alas, the page says otherwise. The ink does not lie.",
            "Not quite, dear reader. Return to the passage when the quiz is done.",
            "A misreading! Fear not, every scholar smudges a line now and then.",
            "Oh dear. The tome sighs softly on its shelf.",
            "No, no. That answer belongs to some other book entirely.",
            "Incorrect, I am afraid. Consult the citation and be wiser for it.",
        ],
        "verdicts": {
            "high": "Magnificent! Your name shall be inscribed in gold leaf upon the reading-room wall.",
            "mid": "A respectable showing. The tome has taught you much, and has more yet to teach.",
            "low": "The stacks are patient, and so am I. Borrow this tome again and read it by candlelight.",
        },
    },
    "quizbeard": {
        "intro": "Ahoy, matey! Cap'n Quizbeard here, and this be the map: \"{title}\". "
                 "Somewhere in these pages lies buried gold. Follow the clues and dig true!",
        "correct": [
            "Arr, a gold doubloon for ye! Into the chest it goes!",
            "Shiver me timbers, that be right! X marks the spot!",
            "Correct! The crew cheers from the crow's nest!",
            "Ye found the treasure, ye clever sea dog!",
            "Aye, that be the one! Hoist the colours!",
            "Right as a fair wind! Another chest for the hold!",
        ],
        "incorrect": [
            "Blimey, that be fool's gold! Off to the brig with that answer!",
            "Arr, wrong turn at the reef, matey.",
            "Nay! The parrot squawks in disappointment.",
            "Ye dug in the wrong sand, sailor.",
            "Walk the plank, wrong answer! But ye stay aboard.",
            "Not this time. The map be trickier than it looks!",
        ],
        "verdicts": {
            "high": "Ye've plundered the whole map! The finest treasure hunter on the seven seas!",
            "mid": "A fair haul, matey. Some gold in the chest, some still buried in the sand.",
            "low": "The treasure escaped ye this voyage. Study the map and set sail again!",
        },
    },
    "deadpan": {
        "intro": "Good. You're here. Today's material is \"{title}\". "
                 "Each question tells you where in the document to look. I will try to contain my excitement.",
        "correct": [
            "Correct. I suppose that was adequate.",
            "Yes. Don't let it go to your head.",
            "Right. I had braced myself for worse.",
            "Correct. Mark the date; it may not happen again.",
            "That is the answer. Fine.",
            "Yes. Somewhere, a gold star was briefly considered.",
        ],
        "incorrect": [
            "No. But I've seen worse. Recently, in fact.",
            "Incorrect. The document was right there.",
            "Wrong. I'm not angry. I'm not anything.",
            "No. Reading is, I'm told, a learnable skill.",
            "That is not it. Let's move on before I sigh audibly.",
            "Incorrect. We'll call it a learning opportunity.",
        ],
        "verdicts": {
            "high": "A strong result. I am, against my better judgement, mildly impressed.",
            "mid": "Middling. Neither a triumph nor a tragedy. Much like most lectures.",
            "low": "Well. That happened. Perhaps read the document before the next quiz.",
        },
    },
}


# Intros without the quiz title, used with PERSONA_LINES=fixed (the default): every line is then the same for
# every quiz, so xAI voices each one once, ever, and replays it from the cache. The title is on screen anyway.
GENERIC_INTROS = {
    "archivist": "Hush now, seeker. I have drawn this tome from the deepest stacks. Its pages have waited for you. "
                 "Read the citations, mind the margins, and let us begin.",
    "quizbeard": "Ahoy, matey! Cap'n Quizbeard here, and this be the map. "
                 "Somewhere in these pages lies buried gold. Follow the clues and dig true!",
    "deadpan": "Good. You're here. Each question tells you where in the document to look. "
               "I will try to contain my excitement.",
}


def stub_lines(persona_id: str, title: str) -> PersonaLines:
    s = STUB_LINES[persona_id]
    fixed = os.environ.get("PERSONA_LINES", "fixed").strip().lower() != "ai"
    return PersonaLines(
        intro=GENERIC_INTROS[persona_id] if fixed else s["intro"].replace("{title}", title),
        correct_reactions=list(s["correct"]),
        incorrect_reactions=list(s["incorrect"]),
        verdicts=dict(s["verdicts"]),
    )
