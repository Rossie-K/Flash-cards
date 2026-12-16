import re
from io import BytesIO

from flask import Flask, render_template, request, jsonify, redirect, url_for
from config import Config
from models import db, Deck, Card

try:
    from pypdf import PdfReader
except Exception:
    PdfReader = None

app = Flask(__name__)
app.config.from_object(Config)
db.init_app(app)

with app.app_context():
    db.create_all()


def extract_text_from_upload(file_storage):
    filename = (file_storage.filename or "").lower()
    raw = file_storage.read()
    if not raw:
        return ""
    if filename.endswith(".pdf"):
        if PdfReader is None:
            raise ValueError("PDF support is not installed. Please install pypdf.")
        reader = PdfReader(BytesIO(raw))
        parts = []
        for page in reader.pages:
            parts.append(page.extract_text() or "")
        return "\n".join(parts)
    # treat as plain text
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="ignore")


def parse_flashcards_from_text(text):
    cards = []
    lines = [ln.strip() for ln in text.splitlines()]
    for ln in lines:
        if not ln:
            continue
        if "|" in ln:
            left, right = ln.split("|", 1)
        elif ":" in ln:
            left, right = ln.split(":", 1)
        elif "\t" in ln:
            left, right = ln.split("\t", 1)
        else:
            continue
        front = left.strip()
        back = right.strip()
        if front and back:
            cards.append({"front": front, "back": back})
    return cards


def parse_quiz_from_text(text):
    # Simple format:
    # Q: question
    # A: answer
    questions = []
    current_q = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.lower().startswith("q:"):
            if current_q and current_q.get("answer"):
                questions.append(current_q)
            current_q = {"question": line[2:].strip(), "answer": ""}
        elif line.lower().startswith("a:") and current_q is not None:
            current_q["answer"] = line[2:].strip()
    if current_q and current_q.get("question") and current_q.get("answer"):
        questions.append(current_q)

    # Fallback: if no Q/A format, derive from flashcard-like lines
    if not questions:
        for c in parse_flashcards_from_text(text):
            questions.append({"question": c["front"], "answer": c["back"]})
    return questions


# ---------- PAGE ROUTES (server-rendered HTML) ---------
@app.route("/")
def index():
    decks = Deck.query.order_by(Deck.id.desc()).all()
    return render_template("index.html", decks=decks)


@app.route("/decks/<int:deck_id>")
def view_deck(deck_id):
    deck = Deck.query.get_or_404(deck_id)
    return render_template("deck.html", deck=deck)


@app.route("/decks/<int:deck_id>/delete", methods=["POST"])
def delete_deck(deck_id):
    deck = Deck.query.get_or_404(deck_id)
    db.session.delete(deck)
    db.session.commit()
    return redirect(url_for("index"))


@app.route("/decks/new", methods=["GET", "POST"])
def new_deck():
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        description = (request.form.get("description") or "").strip()
        if name:
            deck = Deck(name=name, description=description)
            db.session.add(deck)
            db.session.commit()
            return redirect(url_for("view_deck", deck_id=deck.id))
    return render_template("new_deck.html")


@app.route("/import", methods=["GET", "POST"])
def import_content():
    if request.method == "POST":
        deck_id = request.form.get("deck_id")
        mode = (request.form.get("mode") or "flashcards").strip().lower()
        uploaded = request.files.get("docfile")

        if not deck_id:
            return render_template("import.html", decks=Deck.query.order_by(Deck.id.desc()).all(), error="Please choose a deck.")
        deck = Deck.query.get_or_404(int(deck_id))

        if not uploaded or not uploaded.filename:
            return render_template("import.html", decks=Deck.query.order_by(Deck.id.desc()).all(), error="Please upload a .txt or .pdf file.")

        try:
            text = extract_text_from_upload(uploaded)
        except Exception as e:
            return render_template("import.html", decks=Deck.query.order_by(Deck.id.desc()).all(), error=f"Could not read file: {e}")

        if not text.strip():
            return render_template("import.html", decks=Deck.query.order_by(Deck.id.desc()).all(), error="No text found in the uploaded file.")

        created = 0
        if mode == "quiz":
            quiz_items = parse_quiz_from_text(text)
            for item in quiz_items:
                q = (item.get("question") or "").strip()
                a = (item.get("answer") or "").strip()
                if q and a:
                    db.session.add(Card(front=f"Q: {q}", back=a, deck_id=deck.id))
                    created += 1
        else:
            cards = parse_flashcards_from_text(text)
            for c in cards:
                db.session.add(Card(front=c["front"], back=c["back"], deck_id=deck.id))
                created += 1

        if created == 0:
            return render_template(
                "import.html",
                decks=Deck.query.order_by(Deck.id.desc()).all(),
                error="No items found. Use lines like 'Term | Definition' (flashcards) or 'Q: ...' and 'A: ...' (quiz).",
            )

        db.session.commit()
        return redirect(url_for("view_deck", deck_id=deck.id))

    decks = Deck.query.order_by(Deck.id.desc()).all()
    return render_template("import.html", decks=decks, error=None)


# ---------- REST API ROUTES (JSON, for AJAX / future frontend) ---------
@app.route("/api/decks/<int:deck_id>/cards", methods=["GET"])
def get_cards(deck_id):
    deck = Deck.query.get_or_404(deck_id)
    return jsonify([card.to_dict() for card in deck.cards])


@app.route("/api/cards", methods=["POST"])
def add_card():
    data = request.get_json(silent=True) or {}
    front = (data.get("front") or "").strip()
    back = (data.get("back") or "").strip()
    deck_id = data.get("deck_id")
    if not front or not back or not deck_id:
        return jsonify({"error": "front, back, and deck_id are required"}), 400
    deck = Deck.query.get_or_404(int(deck_id))
    card = Card(front=front, back=back, deck_id=deck.id)
    db.session.add(card)
    db.session.commit()
    return jsonify(card.to_dict()), 201


@app.route("/api/cards/<int:card_id>", methods=["DELETE"])
def delete_card(card_id):
    card = Card.query.get_or_404(card_id)
    db.session.delete(card)
    db.session.commit()
    return jsonify({"message": "deleted"}), 200


if __name__ == "__main__":
    app.run(debug=True)