import os
import sqlite3
from datetime import datetime, timedelta
import tkinter as tk
from tkinter import ttk, messagebox


DB_FILENAME = os.path.join(os.path.dirname(__file__), "english.db")


def clean_text(s: str) -> str:
	if s is None:
		return ''
	return ''.join(ch for ch in s if (ord(ch) >= 32 and ord(ch) != 127))




def init_db(db_path=DB_FILENAME):
	try:
		conn = sqlite3.connect(db_path)
		cur = conn.cursor()
		cur.execute(
			"""
			CREATE TABLE IF NOT EXISTS words (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				word TEXT NOT NULL UNIQUE,
				meaning TEXT NOT NULL,
				sentence TEXT NOT NULL,
				added_at TEXT NOT NULL
			)
			"""
		)
		conn.commit()
		# ensure reviews table exists for memorization tracking
		cur.execute(
			"""
			CREATE TABLE IF NOT EXISTS reviews (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				word_id INTEGER NOT NULL,
				rating TEXT NOT NULL,
				reviewed_at TEXT NOT NULL
			)
			"""
		)
		# ensure sentences table exists so each word can have multiple example sentences
		cur.execute(
			"""
			CREATE TABLE IF NOT EXISTS sentences (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				word_id INTEGER NOT NULL,
				sentence TEXT NOT NULL
			)
			"""
		)
		conn.commit()
		# sanitize any existing stored strings to remove stray control bytes
		sanitize_db(conn)
		# ensure `level` column exists (understanding level: hard/normal/easy)
		cur.execute("PRAGMA table_info(words)")
		cols = [r[1] for r in cur.fetchall()]
		if 'level' not in cols:
			try:
				cur.execute("ALTER TABLE words ADD COLUMN level TEXT DEFAULT 'hard'")
				conn.commit()
			except Exception:
				# ignore if cannot alter (older schema handling)
				pass
		# ensure scheduling columns exist: `interval` (days, REAL) and `next_review` (ISO timestamp)
		cur.execute("PRAGMA table_info(words)")
		cols = [r[1] for r in cur.fetchall()]
		if 'interval' not in cols:
			try:
				cur.execute("ALTER TABLE words ADD COLUMN interval REAL DEFAULT 1")
				conn.commit()
			except Exception:
				pass
		if 'next_review' not in cols:
			try:
				cur.execute("ALTER TABLE words ADD COLUMN next_review TEXT DEFAULT ''")
				conn.commit()
			except Exception:
				pass
		conn.close()
	except sqlite3.DatabaseError as e:
		# Database appears malformed. Attempt to back it up and recover any printable text.
		corrupt_path = db_path
		backup_path = db_path + ".broken." + datetime.utcnow().strftime("%Y%m%dT%H%M%S")
		# ensure any open connection is closed before moving file
		try:
			conn.close()
		except Exception:
			pass

		try:
			os.replace(corrupt_path, backup_path)
		except Exception:
			# if replace fails, try rename
			try:
				os.rename(corrupt_path, backup_path)
			except Exception:
				pass

		# create a fresh DB
		conn = sqlite3.connect(db_path)
		cur = conn.cursor()
		cur.execute(
			"""
			CREATE TABLE words (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				word TEXT NOT NULL UNIQUE,
				meaning TEXT NOT NULL,
				sentence TEXT NOT NULL,
				added_at TEXT NOT NULL
			)
			"""
		)
		conn.commit()

		# attempt heuristic salvage from the broken file
		try:
			salvaged = _salvage_printable_triples(backup_path)
			for word, meaning, sentence in salvaged:
				try:
					insert_word(word, meaning, sentence, db_path=db_path)
				except Exception:
					# skip rows that conflict or fail
					continue
		except Exception:
			pass

		conn.close()
		print(f"Warning: database disk image was malformed; backed up to {backup_path}. Created fresh DB and attempted salvage.")
		return


def _salvage_printable_triples(file_path, min_len=3, max_group_gap=64):
	"""Heuristic salvage: extract runs of printable ASCII and group nearby runs into triples.

	Returns list of (word, meaning, sentence) tuples.
	"""
	import re

	with open(file_path, "rb") as f:
		data = f.read()

	# find runs of printable chars (space..~) of length >= min_len
	pattern = re.compile(rb"[\x20-\x7E]{%d,}" % (min_len,))
	matches = [(m.start(), m.group().decode("latin-1", errors="ignore")) for m in pattern.finditer(data)]

	# group neighboring matches by proximity and form triples
	groups = []
	current = []  # list of (pos, text)
	last_pos = None
	for pos, txt in matches:
		if last_pos is None or pos - last_pos <= max_group_gap:
			current.append((pos, txt))
		else:
			if current:
				groups.append(current)
			current = [(pos, txt)]
		last_pos = pos
	if current:
		groups.append(current)

	triples = []
	for grp in groups:
		texts = [t for _, t in grp]
		# if there are at least 3 texts, take consecutive triples
		if len(texts) >= 3:
			# take as many non-overlapping triples as possible
			for i in range(0, len(texts) - 2, 3):
				w = texts[i].strip()
				m = texts[i + 1].strip()
				s = texts[i + 2].strip()
				if len(w) >= min_len and len(m) >= min_len and len(s) >= min_len:
					triples.append((w, m, s))
		# if exactly 2 texts, maybe word+meaning, leave sentence blank
		elif len(texts) == 2:
			w = texts[0].strip(); m = texts[1].strip(); s = ""
			triples.append((w, m, s))
	return triples


def sanitize_db(conn_or_path):
	"""Clean up existing rows in the DB to remove stray control bytes."""
	close_conn = False
	if isinstance(conn_or_path, str):
		conn = sqlite3.connect(conn_or_path)
		close_conn = True
	else:
		conn = conn_or_path
	cur = conn.cursor()
	try:
		# sanitize words table
		cur.execute("SELECT id, word, meaning, sentence FROM words")
		rows = cur.fetchall()
		for rid, word, meaning, sentence in rows:
			nw = clean_text(word)
			nm = clean_text(meaning)
			ns = clean_text(sentence)
			if nw != word or nm != meaning or ns != sentence:
				cur.execute("UPDATE words SET word = ?, meaning = ?, sentence = ? WHERE id = ?", (nw, nm, ns, rid))

		# sanitize sentences table
		cur.execute("SELECT id, sentence FROM sentences")
		rows = cur.fetchall()
		for sid, sentence in rows:
			ns = clean_text(sentence)
			if ns != sentence:
				cur.execute("UPDATE sentences SET sentence = ? WHERE id = ?", (ns, sid))

		conn.commit()
	except Exception:
		try:
			conn.rollback()
		except Exception:
			pass
	finally:
		if close_conn:
			conn.close()


def insert_word(word, meaning, sentence, level='hard', db_path=DB_FILENAME):
	# `sentence` may be a single string or an iterable/list of sentences.
	if not (word and meaning):
		raise ValueError("Word and meaning are required")

	def _clean(s: str) -> str:
		# remove control characters and non-printable bytes, keep common whitespace
		if s is None:
			return ''
		return ''.join(ch for ch in s if (ord(ch) >= 32 and ord(ch) != 127))
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	now = datetime.utcnow().isoformat()
	try:
		# If multiple sentences provided, pick first as primary sentence
		if isinstance(sentence, (list, tuple)):
			primary = _clean(sentence[0].strip()) if sentence else ''
		else:
			primary = _clean(sentence.strip()) if sentence else ''

		# include `level` column if the DB supports it
		cur.execute("PRAGMA table_info(words)")
		cols = [r[1] for r in cur.fetchall()]
		if 'level' in cols:
			# include scheduling fields if available
			if 'interval' in cols and 'next_review' in cols:
				cur.execute(
					"INSERT INTO words (word, meaning, sentence, added_at, level, interval, next_review) VALUES (?, ?, ?, ?, ?, ?, ?)",
					(_clean(word.strip()), _clean(meaning.strip()), primary, now, _clean(level.strip()), 1, now),
				)
			else:
				cur.execute(
					"INSERT INTO words (word, meaning, sentence, added_at, level) VALUES (?, ?, ?, ?, ?)",
					(_clean(word.strip()), _clean(meaning.strip()), primary, now, _clean(level.strip())),
				)
		else:
			cur.execute(
				"INSERT INTO words (word, meaning, sentence, added_at) VALUES (?, ?, ?, ?)",
				(_clean(word.strip()), _clean(meaning.strip()), primary, now),
			)
		wid = cur.lastrowid
		# insert any extra sentences into sentences table
		extras = []
		if isinstance(sentence, (list, tuple)) and len(sentence) > 1:
			extras = [ _clean(s) for s in sentence[1:] if s and s.strip()]
		conn.commit()
		if extras:
			for s in extras:
				cur.execute("INSERT INTO sentences (word_id, sentence) VALUES (?, ?)", (wid, s))
			conn.commit()
		return wid
	except sqlite3.IntegrityError:
		# word already exists: instead of failing, attach additional sentences to existing word
		try:
			conn.rollback()
		except Exception:
			pass
		cur.execute("SELECT id FROM words WHERE word = ?", ( _clean(word.strip()),))
		row = cur.fetchone()
		if row:
			existing_id = row[0]
			# add any provided sentences to sentences table
			extras = []
			if isinstance(sentence, (list, tuple)):
				extras = [ _clean(s) for s in sentence if s and s.strip()]
			else:
				if sentence and sentence.strip():
					extras = [ _clean(sentence) ]
			if extras:
				for s in extras:
					cur.execute("INSERT INTO sentences (word_id, sentence) VALUES (?, ?)", (existing_id, s))
				conn.commit()
			return existing_id
		else:
			raise
	finally:
		conn.close()


def add_sentences_for_word(word_id, sentences, db_path=DB_FILENAME):
	if not sentences:
		return 0
	def _clean(s: str) -> str:
		if s is None:
			return ''
		return ''.join(ch for ch in s if (ord(ch) >= 32 and ord(ch) != 127))
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	count = 0
	for s in sentences:
		if s and s.strip():
			cur.execute("INSERT INTO sentences (word_id, sentence) VALUES (?, ?)", (word_id, _clean(s)))
			count += 1
	conn.commit()
	conn.close()
	return count


def fetch_sentences(word_id, db_path=DB_FILENAME):
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	cur.execute("SELECT sentence FROM sentences WHERE word_id = ? ORDER BY id", (word_id,))
	rows = [r[0] for r in cur.fetchall()]
	conn.close()
	return rows


def fetch_all(db_path=DB_FILENAME):
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	# include level column if present
	cur.execute("PRAGMA table_info(words)")
	cols = [r[1] for r in cur.fetchall()]
	# prefer to return interval and next_review when available
	if 'level' in cols and 'next_review' in cols and 'interval' in cols:
		cur.execute("SELECT id, word, meaning, sentence, added_at, level, interval, next_review FROM words ORDER BY added_at DESC")
	elif 'level' in cols:
		cur.execute("SELECT id, word, meaning, sentence, added_at, level FROM words ORDER BY added_at DESC")
	else:
		cur.execute("SELECT id, word, meaning, sentence, added_at FROM words ORDER BY added_at DESC")
	rows = cur.fetchall()
	conn.close()
	return rows


def search_words(query, db_path=DB_FILENAME):
	"""Search words, meanings, and example sentences (case-insensitive substring match).
	Returns rows in the same format as `fetch_all()`.
	"""
	if not query:
		return fetch_all(db_path)
	q = f"%{query}%"
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	# left join sentences to allow matching additional sentences; use DISTINCT to avoid duplicates
	# include level if available
	cur.execute("PRAGMA table_info(words)")
	cols = [r[1] for r in cur.fetchall()]
	if 'level' in cols:
		# include scheduling columns when present
		cur.execute("PRAGMA table_info(words)")
		cols2 = [r[1] for r in cur.fetchall()]
		if 'interval' in cols2 and 'next_review' in cols2:
			cur.execute(
				"""
				SELECT DISTINCT w.id, w.word, w.meaning, w.sentence, w.added_at, w.level, w.interval, w.next_review
				FROM words w
				LEFT JOIN sentences s ON s.word_id = w.id
				WHERE w.word LIKE ? OR w.meaning LIKE ? OR w.sentence LIKE ? OR s.sentence LIKE ?
				ORDER BY w.added_at DESC
				""",
				(q, q, q, q),
			)
		else:
			cur.execute(
				"""
				SELECT DISTINCT w.id, w.word, w.meaning, w.sentence, w.added_at, w.level
				FROM words w
				LEFT JOIN sentences s ON s.word_id = w.id
				WHERE w.word LIKE ? OR w.meaning LIKE ? OR w.sentence LIKE ? OR s.sentence LIKE ?
				ORDER BY w.added_at DESC
				""",
				(q, q, q, q),
			)
	else:
		cur.execute(
			"""
			SELECT DISTINCT w.id, w.word, w.meaning, w.sentence, w.added_at
			FROM words w
			LEFT JOIN sentences s ON s.word_id = w.id
			WHERE w.word LIKE ? OR w.meaning LIKE ? OR w.sentence LIKE ? OR s.sentence LIKE ?
			ORDER BY w.added_at DESC
			""",
			(q, q, q, q),
		)
	rows = cur.fetchall()
	conn.close()
	return rows


def delete_word_by_id(word_id, db_path=DB_FILENAME):
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	# delete sentences associated, then delete word
	cur.execute("DELETE FROM sentences WHERE word_id = ?", (word_id,))
	cur.execute("DELETE FROM words WHERE id = ?", (word_id,))
	conn.commit()
	changed = cur.rowcount
	conn.close()
	return changed


def fetch_word(word_id, db_path=DB_FILENAME):
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	cur.execute("PRAGMA table_info(words)")
	cols = [r[1] for r in cur.fetchall()]
	if 'level' in cols:
		cur.execute("SELECT id, word, meaning, sentence, added_at, level FROM words WHERE id = ?", (word_id,))
	else:
		cur.execute("SELECT id, word, meaning, sentence, added_at FROM words WHERE id = ?", (word_id,))
	row = cur.fetchone()
	conn.close()
	return row


def update_word(word_id, meaning=None, primary_sentence=None, level=None, db_path=DB_FILENAME):
	"""Update the primary meaning and/or primary sentence for a word.
	Pass None for fields that should not be changed.
	Returns number of rows updated (should be 1 or 0).
	"""
	def _clean(s: str) -> str:
		if s is None:
			return None
		return ''.join(ch for ch in s if (ord(ch) >= 32 and ord(ch) != 127))

	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	fields = []
	vals = []
	if meaning is not None:
		fields.append("meaning = ?")
		vals.append(_clean(meaning.strip()))
	if primary_sentence is not None:
		fields.append("sentence = ?")
		vals.append(_clean(primary_sentence.strip()))
	if level is not None:
		fields.append("level = ?")
		vals.append(_clean(level.strip()))
	if not fields:
		conn.close()
		return 0
	vals.append(word_id)
	sql = f"UPDATE words SET {', '.join(fields)} WHERE id = ?"
	cur.execute(sql, tuple(vals))
	conn.commit()
	changed = cur.rowcount
	conn.close()
	return changed


def replace_sentences(word_id, sentences, db_path=DB_FILENAME):
	"""Replace extra sentences for a word.
	This deletes all rows in `sentences` for the word and inserts the provided list (order preserved).
	Returns number of sentences inserted.
	"""
	def _clean(s: str) -> str:
		if s is None:
			return ''
		return ''.join(ch for ch in s if (ord(ch) >= 32 and ord(ch) != 127))

	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	cur.execute("DELETE FROM sentences WHERE word_id = ?", (word_id,))
	count = 0
	if sentences:
		for s in sentences:
			if s and s.strip():
				cur.execute("INSERT INTO sentences (word_id, sentence) VALUES (?, ?)", (word_id, _clean(s)))
				count += 1
	conn.commit()
	conn.close()
	return count


def record_review(word_id, rating, db_path=DB_FILENAME):
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	cur.execute(
		"INSERT INTO reviews (word_id, rating, reviewed_at) VALUES (?, ?, ?)",
		(word_id, rating, datetime.utcnow().isoformat()),
	)
	conn.commit()
	conn.close()
	try:
		schedule_review(word_id, rating, db_path=db_path)
	except Exception:
		pass


def schedule_review(word_id, rating, db_path=DB_FILENAME):
	"""Update word's interval and next_review based on rating using a simple forgetting-curve heuristic.

	Rules:
	- If no interval set, start at 1 day.
	- If rating == 'easy': interval *= 2 (rounded up)
	- If rating == 'hard': interval = 1
	- next_review = now + interval days
	"""
	from math import ceil
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	cur.execute("PRAGMA table_info(words)")
	cols = [r[1] for r in cur.fetchall()]
	if 'interval' not in cols or 'next_review' not in cols:
		conn.close()
		return

	cur.execute("SELECT interval FROM words WHERE id = ?", (word_id,))
	row = cur.fetchone()
	if row and row[0]:
		interval = float(row[0])
	else:
		interval = 1.0

	if rating == 'easy':
		new_interval = max(1, ceil(interval * 2.0))
	elif rating == 'hard':
		# For 'hard' responses, require immediate re-review: keep interval small
		new_interval = 1
	else:
		# fallback: keep current interval
		new_interval = max(1, ceil(interval))

	# If hard, schedule next review for immediate re-review (now)
	if rating == 'hard':
		next_dt = datetime.utcnow()
	else:
		next_dt = datetime.utcnow() + timedelta(days=new_interval)
	next_iso = next_dt.isoformat()
	cur.execute("UPDATE words SET interval = ?, next_review = ? WHERE id = ?", (new_interval, next_iso, word_id))
	conn.commit()
	conn.close()



def get_words_random(db_path=DB_FILENAME):
	# Return words due for review (next_review <= now or next_review empty), prioritize Hard items
	conn = sqlite3.connect(db_path)
	cur = conn.cursor()
	cur.execute("PRAGMA table_info(words)")
	cols = [r[1] for r in cur.fetchall()]
	now_iso = datetime.utcnow().isoformat()
	rows = []
	if 'next_review' in cols:
		# select due rows; include level and interval if present
		if 'level' in cols:
			cur.execute("SELECT id, word, meaning, sentence, added_at, level, interval, next_review FROM words WHERE next_review <= ? OR next_review = '' ORDER BY added_at DESC", (now_iso,))
		else:
			cur.execute("SELECT id, word, meaning, sentence, added_at, interval, next_review FROM words WHERE next_review <= ? OR next_review = '' ORDER BY added_at DESC", (now_iso,))
		rows = cur.fetchall()
	else:
		# fallback: all words
		rows = fetch_all(db_path)
	conn.close()

	# prioritize hard items by placing them earlier, then shuffle within groups
	hard = [r for r in rows if (len(r) >= 6 and r[5] == 'hard')]
	other = [r for r in rows if not (len(r) >= 6 and r[5] == 'hard')]
	import random
	random.shuffle(hard)
	random.shuffle(other)
	combined = hard + other
	return combined


class EnglishDBApp:
	def __init__(self, root):
		self.root = root
		self.root.title("English Word Database")
		self.build_ui()

	def build_ui(self):
		frm = ttk.Frame(self.root, padding=12)
		frm.grid(sticky="nsew")

		ttk.Label(frm, text="Word:").grid(row=0, column=0, sticky="w")
		self.entry_word = ttk.Entry(frm, width=40)
		self.entry_word.grid(row=0, column=1, sticky="ew", pady=2)

		ttk.Label(frm, text="Meaning:").grid(row=1, column=0, sticky="w")
		self.entry_meaning = ttk.Entry(frm, width=60)
		self.entry_meaning.grid(row=1, column=1, sticky="ew", pady=2)

		ttk.Label(frm, text="Sentences:").grid(row=2, column=0, sticky="nw")
		self.sentence_container = ttk.Frame(frm)
		self.sentence_container.grid(row=2, column=1, sticky="ew", pady=2)
		self.sentence_widgets = []

		def add_sentence_widget(initial_text=""):
			txt = tk.Text(self.sentence_container, width=60, height=3)
			txt.insert("1.0", initial_text)
			txt.pack(fill="x", pady=2)
			self.sentence_widgets.append(txt)
			return txt

		# start with one sentence widget
		add_sentence_widget()

		btn_add_sentence = ttk.Button(frm, text="+ Add sentence", command=lambda: add_sentence_widget())
		btn_add_sentence.grid(row=2, column=2, sticky="w", padx=(6,0))

		btn_frame = ttk.Frame(frm)
		btn_frame.grid(row=3, column=1, sticky="e", pady=(8, 0))

		self.btn_add = ttk.Button(btn_frame, text="Add", command=self.on_add)
		self.btn_add.grid(row=0, column=0, padx=4)

		self.btn_clear = ttk.Button(btn_frame, text="Clear", command=self.clear_inputs)
		self.btn_clear.grid(row=0, column=1, padx=4)

		self.btn_view = ttk.Button(btn_frame, text="View All", command=self.on_view_all)
		self.btn_view.grid(row=0, column=2, padx=4)
		self.btn_memorize = ttk.Button(btn_frame, text="Memorize", command=self.on_memorize)
		self.btn_memorize.grid(row=0, column=3, padx=4)

		self.status = ttk.Label(frm, text="Ready", foreground="green")
		self.status.grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))

		# layout config
		self.root.columnconfigure(0, weight=1)
		frm.columnconfigure(1, weight=1)

	def set_status(self, text, color="green"):
		self.status.config(text=text, foreground=color)

	def clear_inputs(self):
		self.entry_word.delete(0, tk.END)
		self.entry_meaning.delete(0, tk.END)
		for w in self.sentence_widgets:
			try:
				w.delete("1.0", tk.END)
			except Exception:
				pass
		self.set_status("Cleared", "black")

	def on_add(self):
		word = self.entry_word.get()
		meaning = self.entry_meaning.get()
		# gather all sentences from sentence widgets
		sentence_list = [w.get("1.0", tk.END).strip() for w in self.sentence_widgets]
		# filter out empty
		sentence_list = [s for s in sentence_list if s]
		try:
			if not word.strip():
				messagebox.showwarning("Validation", "Please enter a word.")
				return
			# new words default to 'hard'
			if len(sentence_list) == 0:
				insert_word(word, meaning, "", level='hard')
			elif len(sentence_list) == 1:
				insert_word(word, meaning, sentence_list[0], level='hard')
			else:
				insert_word(word, meaning, sentence_list, level='hard')
			self.set_status(f"Inserted '{word}'", "green")
			self.clear_inputs()
		except sqlite3.IntegrityError:
			self.set_status(f"Word '{word}' already exists", "orange")
		except Exception as e:
			self.set_status(f"Error: {e}", "red")

	def on_view_all(self):
		rows = fetch_all()
		win = tk.Toplevel(self.root)
		win.title("All Words")
		win.geometry("800x400")

		# show columns in order: word, meaning, sentences, level (keep id but place last and hide it)
		cols = ("word", "meaning", "sentence", "level", "id")
		# include next_review column before level
		cols = ("word", "meaning", "sentence", "next_review", "level", "id")
		tree = ttk.Treeview(win, columns=cols, show="headings")
		for c in cols:
			# hide id column visually
			if c == 'id':
				tree.heading(c, text='')
				tree.column(c, anchor="w", width=0, stretch=False)
			else:
				tree.heading(c, text=c)
				tree.column(c, anchor="w")
		tree.pack(fill="both", expand=True)

		for r in rows:
			# insert values in order (word, meaning, sentence, level, id)
			# if scheduling columns present, positions: id, word, meaning, sentence, added_at, level, interval, next_review
			if len(r) >= 8:
				tree.insert("", "end", values=(r[1], r[2], r[3], r[7], r[5], r[0]))
			elif len(r) >= 6:
				# no scheduling columns
				tree.insert("", "end", values=(r[1], r[2], r[3], '', r[5], r[0]))
			else:
				tree.insert("", "end", values=(r[1], r[2], r[3], '', '', r[0]))

		btn_frame = ttk.Frame(win, padding=6)
		btn_frame.pack(fill="x")

		def delete_selected():
			sel = tree.selection()
			if not sel:
				messagebox.showinfo("Delete", "No row selected")
				return
			vals = tree.item(sel[0])["values"]
			# id is stored in the last column
			wid = vals[4]
			if not messagebox.askyesno("Confirm", f"Delete word id={wid} ?"):
				return
			try:
				changed = delete_word_by_id(wid)
				if changed:
					tree.delete(sel[0])
					self.set_status(f"Deleted id={wid}", "black")
				else:
					messagebox.showwarning("Delete", "No row deleted (id not found)")
			except Exception as e:
				messagebox.showerror("Delete error", str(e))

		def refresh():
			for i in tree.get_children():
				tree.delete(i)
			for r in fetch_all():
				if len(r) >= 8:
					tree.insert("", "end", values=(r[1], r[2], r[3], r[7], r[5], r[0]))
				elif len(r) >= 6:
					tree.insert("", "end", values=(r[1], r[2], r[3], '', r[5], r[0]))
				else:
					tree.insert("", "end", values=(r[1], r[2], r[3], '', '', r[0]))

		btn_delete = ttk.Button(btn_frame, text="Delete Selected", command=delete_selected)
		btn_delete.pack(side="left", padx=(0, 6))

		btn_refresh = ttk.Button(btn_frame, text="Refresh", command=refresh)
		btn_refresh.pack(side="left", padx=(0, 6))

		btn_close = ttk.Button(btn_frame, text="Close", command=win.destroy)
		btn_close.pack(side="right")

	def on_memorize(self):
		rows = get_words_random()
		if not rows:
			messagebox.showinfo("Memorize", "No words available to memorize.")
			return

		idx = {"i": 0}

		win = tk.Toplevel(self.root)
		win.title("Memorize Words")
		win.geometry("500x200")

		frm = ttk.Frame(win, padding=12)
		frm.pack(fill="both", expand=True)

		lbl_word = ttk.Label(frm, text="", font=(None, 20))
		lbl_word.pack(pady=(10, 8))

		lbl_progress = ttk.Label(frm, text="")
		lbl_progress.pack()

		def show_current():
			i = idx["i"]
			if i >= len(rows):
				lbl_word.config(text="Done")
				lbl_progress.config(text=f"Completed {len(rows)} words")
				btn_hard.config(state="disabled")
				btn_easy.config(state="disabled")
				return
			# rows may include level at index 5
			if len(rows[i]) >= 6:
				wid, w, m, s, at, lvl = rows[i]
			else:
				wid, w, m, s, at = rows[i]
				lvl = 'hard'
			lbl_word.config(text=w)
			# show the word without level badge or color
			try:
				lbl_word.config(foreground='black')
			except Exception:
				pass
			lbl_progress.config(text=f"{i+1} / {len(rows)}")

		def rate_and_next(rating):
			i = idx["i"]
			if i >= len(rows):
				return
			wid = rows[i][0]
			try:
				# update word level according to rating
				try:
					update_word(wid, level=rating)
				except Exception:
					pass
				record_review(wid, rating)
			except Exception as e:
				print("Record review error:", e)
			# If user marked 'hard', do not advance index so the same word is reviewed immediately again
			if rating != 'hard':
				idx["i"] += 1
			show_current()

		btn_frame = ttk.Frame(frm, padding=8)
		btn_frame.pack(pady=(12, 0))

		btn_hard = ttk.Button(btn_frame, text="Hard", command=lambda: rate_and_next("hard"))
		btn_hard.grid(row=0, column=0, padx=6)

		btn_easy = ttk.Button(btn_frame, text="Easy", command=lambda: rate_and_next("easy"))
		btn_easy.grid(row=0, column=1, padx=6)

		show_current()


def main():
	init_db()
	root = tk.Tk()
	app = EnglishDBApp(root)
	root.mainloop()


if __name__ == "__main__":
	main()

