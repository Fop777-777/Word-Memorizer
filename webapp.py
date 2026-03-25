from flask import Flask, render_template, request, redirect, url_for, session, flash
import os
# prefer production_db when DATABASE_URL present (Render/Postgres); fall back to EnglishDataBase for local dev
if os.environ.get('DATABASE_URL'):
    from production_db import init_db, insert_word, fetch_all, delete_word_by_id, get_words_random, record_review, search_words, fetch_word, replace_sentences, update_word
else:
    from EnglishDataBase import init_db, insert_word, fetch_all, delete_word_by_id, get_words_random, record_review, search_words, fetch_word, replace_sentences, update_word
from datetime import datetime

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "dev-secret-key")

try:
    # prefer the default UTF-8 loader; if your templates are non-UTF8 encoded,
    # re-save them as UTF-8. The app will fall back to default loader.
    pass
except Exception:
    pass

# ensure DB exists
init_db()


@app.route('/', methods=['GET', 'POST'])
def index():
    if request.method == 'POST':
        word = request.form.get('word', '').strip()
        meaning = request.form.get('meaning', '').strip()
        # gather possibly multiple sentence inputs
        sentences = request.form.getlist('sentence')
        # normalize and filter
        sentences = [s.strip() for s in sentences if s and s.strip()]
        try:
            if not word:
                flash('Word is required', 'warning')
            else:
                if len(sentences) == 0:
                    insert_word(word, meaning, "")
                elif len(sentences) == 1:
                    insert_word(word, meaning, sentences[0])
                else:
                    insert_word(word, meaning, sentences)
                flash(f"Inserted '{word}'", 'success')
        except Exception as e:
            flash(str(e), 'danger')
        return redirect(url_for('index'))

    return render_template('index.html')


@app.route('/view', methods=['GET', 'POST'])
def view_all():
    # support server-side search via ?q=term
    q = request.args.get('q', '')
    # filter mode: 'due' to show only due items, 'all' to show everything
    filter_mode = request.args.get('filter', 'all')

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'delete':
            try:
                wid = int(request.form.get('id'))
                delete_word_by_id(wid)
                flash(f'Deleted id={wid}', 'info')
            except Exception as e:
                flash(str(e), 'danger')
        return redirect(url_for('view_all'))

    # choose source rows: search if query provided, otherwise full list
    if q:
        rows = search_words(q)
    else:
        rows = fetch_all()
    # attach extra sentences for each word and normalize into dicts so template doesn't depend on tuple indices
    rows_with_sentences = []
    for r in rows:
        # r may be (id, word, meaning, sentence, added_at) or include level at index 5
        try:
            wid = r[0]
            word = r[1]
            meaning = r[2]
            primary = r[3] if len(r) > 3 else ''
            added_at = r[4] if len(r) > 4 else ''
            level = r[5] if len(r) > 5 else 'hard'
        except Exception:
            # fallback: map by position as available
            wid = r[0]
            word = r[1]
            meaning = r[2] if len(r) > 2 else ''
            primary = r[3] if len(r) > 3 else ''
            added_at = r[4] if len(r) > 4 else ''
            level = r[5] if len(r) > 5 else 'hard'

        sents = []
        try:
            sents = __import__('EnglishDataBase').fetch_sentences(wid)
        except Exception:
            sents = []

        # next_review may be present in the row (position depends on fetch_all/search_words)
        next_review = ''
        try:
            if len(r) >= 8:
                next_review = r[7]
            elif len(r) >= 7 and isinstance(r[6], (str,)):
                # fallback: if only next_review present in position 6
                next_review = r[6]
        except Exception:
            next_review = ''

        rows_with_sentences.append({
            'id': wid,
            'word': word,
            'meaning': meaning,
            'primary': primary,
            'added_at': added_at,
            'level': level,
            'sents': sents,
            'next_review': next_review,
        })

    # apply filter: due only or all
    def _parse_next(n):
        if not n:
            return None
        try:
            return datetime.fromisoformat(n)
        except Exception:
            return None

    def _is_due(item):
        nr = _parse_next(item.get('next_review'))
        if nr is None:
            return True
        return nr <= datetime.now()

    if filter_mode == 'due':
        filtered = [r for r in rows_with_sentences if _is_due(r)]
        # sort due items by next_review ascending (None/empty -> earliest)
        def _key(item):
            dt = _parse_next(item.get('next_review'))
            return dt or datetime.min
        filtered.sort(key=_key)
    else:
        # default: show all, sorted by word
        filtered = sorted(rows_with_sentences, key=lambda i: (i.get('word') or '').lower())

    return render_template('view.html', rows=filtered, q=q, filter_mode=filter_mode)



@app.route('/edit/<int:wid>', methods=['GET', 'POST'])
def edit_word(wid):
    if request.method == 'POST':
        # update meaning and sentences
        meaning = request.form.get('meaning', '').strip()
        primary = request.form.get('primary_sentence', '').strip()
        level = request.form.get('level', 'normal').strip()
        # gather all sentence inputs (primary + extras)
        extras = request.form.getlist('sentence')
        # filter out values that are empty or equal to primary (we will store extras separately)
        extras = [s.strip() for s in extras if s and s.strip()]
        try:
            update_word(wid, meaning=meaning, primary_sentence=primary, level=level)
            # replace extra sentences (do not include primary)
            replace_sentences(wid, extras)
            flash('Updated', 'success')
        except Exception as e:
            flash(str(e), 'danger')
        return redirect(url_for('view_all'))

    row = fetch_word(wid)
    if not row:
        flash('Word not found', 'warning')
        return redirect(url_for('view_all'))
    # fetch extra sentences
    sents = []
    try:
        sents = __import__('EnglishDataBase').fetch_sentences(wid)
    except Exception:
        sents = []
    # row may be (id, word, meaning, sentence, added_at) or include level
    level = row[5] if len(row) >= 6 else 'hard'
    return render_template('edit.html', row=row, sents=sents, level=level)


@app.route('/memorize/start')
def memorize_start():
    rows = get_words_random()
    ids = [r[0] for r in rows]
    session['memorize_ids'] = ids
    session['memorize_idx'] = 0
    return redirect(url_for('memorize'))


@app.route('/memorize', methods=['GET', 'POST'])
def memorize():
    ids = session.get('memorize_ids') or []
    idx = session.get('memorize_idx', 0)
    state = session.get('memorize_state', 'word')
    if request.method == 'POST':
        # two possible actions: reveal (show meaning+sentences) or rating (advance)
        if request.form.get('action') == 'reveal':
            session['memorize_state'] = 'answer'
            return redirect(url_for('memorize'))

        rating = request.form.get('rating')
        if rating is not None:
            if 0 <= idx < len(ids):
                try:
                    # update stored level for this word according to rating
                    try:
                        update_word(ids[idx], level=rating)
                    except Exception:
                        pass
                    record_review(ids[idx], rating)
                except Exception:
                    pass
            # If user marked 'hard', keep the same index so the same word is shown again immediately
            if rating == 'hard':
                session['memorize_idx'] = idx
            else:
                session['memorize_idx'] = idx + 1
            session['memorize_state'] = 'word'
        return redirect(url_for('memorize'))

    if not ids or idx >= len(ids):
        return render_template('memorize_done.html')

    # fetch current word
    rows = fetch_all()
    # build dict by id
    d = {r[0]: r for r in rows}
    cur = d.get(ids[idx])
    if cur is None:
        # skip if missing
        session['memorize_idx'] = idx + 1
        return redirect(url_for('memorize'))

    # cur is (id, word, meaning, sentence, added_at) and may include level
    # prepare sentences
    sents = []
    try:
        sents = __import__('EnglishDataBase').fetch_sentences(cur[0])
    except Exception:
        sents = []

    level = cur[5] if len(cur) >= 6 else 'hard'
    revealed = (state == 'answer')
    return render_template('memorize.html', word=cur[1], meaning=cur[2], primary=cur[3], sents=sents, revealed=revealed, index=idx + 1, total=len(ids), level=level)


if __name__ == '__main__':
    app.run(debug=True)
