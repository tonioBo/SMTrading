"""The «banco di prova» of the local models (owner's request of 11/12, the 16 GB card): every single-card use of
docs/idee/2026-12-09-usi-scheda-video-16gb.md measured on the candidate models, so that a model is chosen per use
with numbers. Spec: docs/superpowers/specs/2026-12-11-banco-prova-modelli-design.md.
`python -m smtrading.cli modelli-valuta --elenco | (--uso ID … | --tutti-gli-usi) (--modello NOME … | --tutti)`.

Writes NOTHING: the database is only read (one session, rolled back), the engines are called directly."""
