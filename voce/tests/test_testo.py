from app.testo import dividi, dividi_frasi, normalizza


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
