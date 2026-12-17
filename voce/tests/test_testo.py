import re
from itertools import pairwise

from app.testo import dividi, dividi_frasi, normalizza, raggruppa


def test_frasi_base():
    assert dividi_frasi("Buonasera a tutti. Oggi il mercato sale! Domani? Vedremo.") == [
        "Buonasera a tutti.", "Oggi il mercato sale!", "Domani?", "Vedremo."]


def test_decimali_e_abbreviazioni_non_spezzano():
    f = dividi_frasi("Il titolo vale 12.5 dollari. Lo dice il dott. Rossi di Acme S.p.A. oggi.")
    assert f[0] == "Il titolo vale 12.5 dollari."
    assert f[1].startswith("Lo dice il dott. Rossi")


def test_paragrafi():
    p = dividi("Primo. Secondo.\n\nTerzo paragrafo.\n\n\n  \n")
    assert p == [["Primo.", "Secondo."], ["Terzo paragrafo."]]


def test_normalizza():
    t = normalizza("L'S&P 500 sale del 0,4% e il petrolio a $70.")
    assert "esse and pi" in t and "A and B" in normalizza("A&B") and "per cento" in t and "70 dollari" in t
    assert dividi("   \n\n ") == []


# -- short pieces for VoxCPM2 (prova vera 17/12: a 1.768-character paragraph read in one call skipped and repeated the
# numbers of the accounts; in pieces of <= 350 characters all 29 numbers were right) ---------------------------------

CONTI = ("Passiamo ai nostri conti. Il Portafoglio Reale USA chiude la giornata con un guadagno di 2,93 euro, più 0,49 "
         "per cento. Le operazioni di oggi: abbiamo venduto una frazione di azione di Motorola Solutions a 552 dollari; "
         "abbiamo comprato una frazione di azione di Palo Alto Networks a 431 dollari. In portafoglio abbiamo 8 "
         "posizioni. " + " ".join(
             f"Titolo {i} Inc., una frazione di azione: una perdita latente di {i},{i}9 euro, meno {i}.{i}26 per "
             f"cento, con lo stop a 1.0{i}0,5 dollari. Amazon.com resta a {i}37 dollari."
             for i in range(1, 9)))


def test_raggruppa_al_massimo_350_e_in_ordine():
    frasi = dividi_frasi(CONTI)
    gruppi = raggruppa(frasi)
    assert len(gruppi) > 1
    assert all(len(g) <= 350 for g in gruppi)
    assert " ".join(gruppi) == " ".join(frasi)  # nothing lost, nothing reordered
    # greedy: two neighbouring groups would not fit together
    assert all(len(a) + 1 + len(b) > 350 for a, b in pairwise(gruppi))


def test_raggruppa_mai_a_meta_frase():
    frasi = dividi_frasi(CONTI)
    gruppi = raggruppa(frasi)
    # every group is a whole run of sentences
    i = 0
    for g in gruppi:
        pezzo = []
        while " ".join(pezzo) != g:
            assert i < len(frasi), g
            pezzo.append(frasi[i])
            i += 1
    assert i == len(frasi)


def test_raggruppa_nessun_numero_spezzato():
    numeri = re.findall(r"\d[\d.,]*\d|\d", CONTI)
    gruppi = raggruppa(dividi_frasi(CONTI), massimo=60)  # small cap: as many cuts as possible
    for n in numeri:
        assert any(re.search(rf"(?<![\d.,]){re.escape(n)}(?![\d])", g) for g in gruppi), n
    # and no group starts or ends inside a number
    for a, b in pairwise(gruppi):
        assert not (a[-1].isdigit() and b[0].isdigit()), (a, b)


def test_raggruppa_frase_lunga_resta_intera():
    lunga = "Una frase lunghissima " + "con molti numeri come 1.234,56 dollari " * 12 + "e niente punti."
    assert len(lunga) > 350
    assert raggruppa(["Corta.", lunga, "Altra corta."]) == ["Corta.", lunga, "Altra corta."]
    assert raggruppa([]) == []
