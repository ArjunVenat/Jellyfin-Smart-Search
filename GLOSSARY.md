# Jellyfin Smart Search

Finding moments inside the videos of a personal Jellyfin library by describing them in plain words.

## Language

### What search returns

**Moment**:
The thing a user is looking for and gets back from a search: a point inside a **Media item**, identified by that item and a timestamp.
_Avoid_: Scene (as a name for a result), clip, hit

**Media item**:
A single movie or TV episode in the user's Jellyfin library.
_Avoid_: Video, file, title (a title is metadata, not the item)

### How users search

**Title search**:
Jellyfin's built-in search over titles and other metadata; it returns **Media items** by name.
_Avoid_: Normal search

**Smart search**:
Searching by describing what happens on screen; it returns **Moments**, grouped by the **Media item** they point into. The user picks it or **Title search** with a toggle on the search bar.
_Avoid_: Feature flag (the toggle is a user's choice, not a deployment switch), semantic search

### What gets indexed

**Segment**:
The unit of a **Media item** that is indexed and ranked; a **Moment** points into one. Whether a segment is a **Shot**, a **Scene**, or a fixed window is an open decision.
_Avoid_: Chunk, clip

**Shot**:
In the film sense: one continuous camera take, bounded by two cuts.
_Avoid_: Using it to mean the indexed unit (that is a **Segment**)

**Scene**:
In the film sense: a group of **Shots** in one place and continuous time.
_Avoid_: Using it to mean the indexed unit or a search result

### How search is judged

**Labelled span**:
The stretch of a **Media item** marked as the answer to an eval query: where landing would satisfy the searcher. For a visual query, from when what it describes first becomes visible to when it stops; for a dialogue query, the whole exchange containing the line. A returned **Moment** that falls inside it (or just before it) is a hit.
_Avoid_: Ground truth timestamp, answer segment

**Misquote**:
A line typed the way someone remembers it, where the wording differs from what is said. It has one intended line in one intended **Media item**.
_Avoid_: Using it for errors made by a program (those are generated quotes)

**Absent quote**:
A line that nobody says in any searchable **Media item**. The right outcome is no confident answer.
_Avoid_: Negative query, no-answer query

**Locked set**:
The eval queries, drawn from titles never used for tuning, that decide whether search passes. The rest are practice.
_Avoid_: Test set (for quote search), holdout
