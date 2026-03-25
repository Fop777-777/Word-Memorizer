import os
from datetime import datetime, timedelta
from math import ceil
from sqlalchemy import (create_engine, Column, Integer, String, Text, DateTime, Float, ForeignKey)
from sqlalchemy.orm import declarative_base, sessionmaker, relationship

DATABASE_URL = os.environ.get('DATABASE_URL')
if not DATABASE_URL:
    # fallback to local sqlite file
    DATABASE_URL = f"sqlite:///{os.path.join(os.path.dirname(__file__), 'english.db')}"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if DATABASE_URL.startswith('sqlite') else {})
Session = sessionmaker(bind=engine)
Base = declarative_base()


class Word(Base):
    __tablename__ = 'words'
    id = Column(Integer, primary_key=True)
    word = Column(String, unique=True, nullable=False)
    meaning = Column(Text, nullable=False)
    sentence = Column(Text, nullable=False)  # primary sentence
    added_at = Column(DateTime, default=datetime.utcnow)
    level = Column(String, default='hard')
    interval = Column(Float, default=1.0)
    next_review = Column(DateTime, nullable=True)
    extras = relationship('Sentence', back_populates='word', cascade='all, delete-orphan')
    reviews = relationship('Review', back_populates='word', cascade='all, delete-orphan')


class Sentence(Base):
    __tablename__ = 'sentences'
    id = Column(Integer, primary_key=True)
    word_id = Column(Integer, ForeignKey('words.id'), nullable=False)
    sentence = Column(Text, nullable=False)
    word = relationship('Word', back_populates='extras')


class Review(Base):
    __tablename__ = 'reviews'
    id = Column(Integer, primary_key=True)
    word_id = Column(Integer, ForeignKey('words.id'), nullable=False)
    rating = Column(String, nullable=False)
    reviewed_at = Column(DateTime, default=datetime.utcnow)
    word = relationship('Word', back_populates='reviews')


def init_db():
    Base.metadata.create_all(engine)


def _clean(s: str) -> str:
    if s is None:
        return ''
    return ''.join(ch for ch in s if (ord(ch) >= 32 and ord(ch) != 127))


def insert_word(word, meaning, sentence, level='hard'):
    if not (word and meaning):
        raise ValueError('Word and meaning required')
    sess = Session()
    now = datetime.utcnow()
    if isinstance(sentence, (list, tuple)):
        primary = _clean(sentence[0].strip()) if sentence else ''
        extras = [ _clean(s) for s in sentence[1:] if s and s.strip()]
    else:
        primary = _clean(sentence.strip()) if sentence else ''
        extras = []

    w = sess.query(Word).filter_by(word=_clean(word.strip())).first()
    if w:
        # add extras
        for s in extras:
            w.extras.append(Sentence(sentence=s))
        sess.commit()
        wid = w.id
        sess.close()
        return wid

    new = Word(word=_clean(word.strip()), meaning=_clean(meaning.strip()), sentence=primary, added_at=now, level=_clean(level.strip()), interval=1.0, next_review=now)
    for s in extras:
        new.extras.append(Sentence(sentence=s))
    sess.add(new)
    sess.commit()
    wid = new.id
    sess.close()
    return wid


def fetch_sentences(word_id):
    sess = Session()
    rows = sess.query(Sentence).filter_by(word_id=word_id).order_by(Sentence.id).all()
    out = [r.sentence for r in rows]
    sess.close()
    return out


def fetch_all():
    sess = Session()
    rows = sess.query(Word).order_by(Word.added_at.desc()).all()
    out = []
    for w in rows:
        nr = w.next_review.isoformat() if w.next_review else ''
        out.append((w.id, w.word, w.meaning, w.sentence, w.added_at.isoformat(), w.level, float(w.interval), nr))
    sess.close()
    return out


def search_words(query):
    if not query:
        return fetch_all()
    q = f"%{query}%"
    sess = Session()
    words = sess.query(Word).filter((Word.word.ilike(q)) | (Word.meaning.ilike(q)) | (Word.sentence.ilike(q))).all()
    # also search extra sentences
    extra = sess.query(Sentence).filter(Sentence.sentence.ilike(q)).all()
    ids = {w.id for w in words}
    for s in extra:
        ids.add(s.word_id)
    out = []
    for wid in ids:
        w = sess.query(Word).get(wid)
        nr = w.next_review.isoformat() if w.next_review else ''
        out.append((w.id, w.word, w.meaning, w.sentence, w.added_at.isoformat(), w.level, float(w.interval), nr))
    sess.close()
    return out


def delete_word_by_id(word_id):
    sess = Session()
    w = sess.query(Word).get(word_id)
    if not w:
        sess.close()
        return 0
    sess.delete(w)
    sess.commit()
    sess.close()
    return 1


def fetch_word(word_id):
    sess = Session()
    w = sess.query(Word).get(word_id)
    if not w:
        sess.close()
        return None
    nr = w.next_review.isoformat() if w.next_review else ''
    row = (w.id, w.word, w.meaning, w.sentence, w.added_at.isoformat(), w.level, float(w.interval), nr)
    sess.close()
    return row


def update_word(word_id, meaning=None, primary_sentence=None, level=None):
    sess = Session()
    w = sess.query(Word).get(word_id)
    if not w:
        sess.close()
        return 0
    if meaning is not None:
        w.meaning = _clean(meaning)
    if primary_sentence is not None:
        w.sentence = _clean(primary_sentence)
    if level is not None:
        w.level = _clean(level)
    sess.commit()
    changed = 1
    sess.close()
    return changed


def replace_sentences(word_id, sentences):
    sess = Session()
    w = sess.query(Word).get(word_id)
    if not w:
        sess.close()
        return 0
    # delete existing extras
    w.extras = []
    count = 0
    if sentences:
        for s in sentences:
            if s and s.strip():
                w.extras.append(Sentence(sentence=_clean(s)))
                count += 1
    sess.commit()
    sess.close()
    return count


def record_review(word_id, rating):
    sess = Session()
    r = Review(word_id=word_id, rating=rating, reviewed_at=datetime.utcnow())
    sess.add(r)
    sess.commit()
    sess.close()
    try:
        schedule_review(word_id, rating)
    except Exception:
        pass


def schedule_review(word_id, rating):
    sess = Session()
    w = sess.query(Word).get(word_id)
    if not w:
        sess.close()
        return
    interval = float(w.interval) if w.interval else 1.0
    if rating == 'easy':
        new_interval = max(1, ceil(interval * 2.0))
    elif rating == 'hard':
        new_interval = 1
    else:
        new_interval = max(1, ceil(interval))

    if rating == 'hard':
        next_dt = datetime.utcnow()
    else:
        next_dt = datetime.utcnow() + timedelta(days=new_interval)

    w.interval = float(new_interval)
    w.next_review = next_dt
    sess.commit()
    sess.close()


def get_words_random():
    sess = Session()
    now = datetime.utcnow()
    rows = sess.query(Word).filter((Word.next_review <= now) | (Word.next_review == None)).all()
    out = []
    for w in rows:
        nr = w.next_review.isoformat() if w.next_review else ''
        out.append((w.id, w.word, w.meaning, w.sentence, w.added_at.isoformat(), w.level, float(w.interval), nr))
    sess.close()
    import random
    hard = [r for r in out if (len(r) >= 6 and r[5] == 'hard')]
    other = [r for r in out if not (len(r) >= 6 and r[5] == 'hard')]
    random.shuffle(hard)
    random.shuffle(other)
    return hard + other
