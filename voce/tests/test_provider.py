"""GPU/CPU choice for the ONNX session (onnxruntime mocked: no GPU needed)."""

import pytest

from app.tts import CPU, CUDA, OPZIONI_CUDA, apri_sessione


class FintaSessione:
    def __init__(self, providers):
        self._p = providers

    def get_providers(self):
        return self._p


class FintoOrt:
    """onnxruntime stand-in. cuda: what happens to a session asking for CUDA ("ok", "ignorato", "errore")."""

    def __init__(self, disponibili, cuda="ok", preload=True):
        self._disp = disponibili
        self._cuda = cuda
        self.chiamate: list[list] = []
        self.preload = 0
        if preload:
            self.preload_dlls = self._preload

    def _preload(self):
        self.preload += 1

    def get_available_providers(self):
        return list(self._disp)

    def InferenceSession(self, modello, sess_options=None, providers=None):  # noqa: N802
        self.chiamate.append(providers)
        nomi = [p[0] if isinstance(p, tuple) else p for p in providers]
        if CUDA in nomi:
            if self._cuda == "errore":
                raise RuntimeError("libcudnn.so.9: cannot open shared object file")
            if self._cuda == "ignorato":  # what onnxruntime-gpu does with no device: silently CPU only
                return FintaSessione([CPU])
        return FintaSessione(nomi)


def test_immagine_cpu_resta_su_cpu():
    ort = FintoOrt([CPU])
    sess, prov, nota = apri_sessione(ort, "m.onnx", None, "auto")
    assert prov == CPU and "senza CUDA" in nota
    assert ort.chiamate == [[CPU]] and ort.preload == 0


def test_gpu_disponibile_usa_cuda():
    ort = FintoOrt([CUDA, CPU])
    sess, prov, nota = apri_sessione(ort, "m.onnx", None, "auto")
    assert prov == CUDA and nota is None
    assert ort.chiamate == [[(CUDA, OPZIONI_CUDA), CPU]] and ort.preload == 1
    assert sess.get_providers()[0] == CUDA


def test_senza_preload_dlls_funziona_lo_stesso():
    ort = FintoOrt([CUDA, CPU], preload=False)
    assert apri_sessione(ort, "m.onnx", None, "auto")[1] == CUDA


@pytest.mark.parametrize("richiesto", ["auto", "cuda"])
def test_cuda_ignorato_ricade_su_cpu(richiesto):
    ort = FintoOrt([CUDA, CPU], cuda="ignorato")
    sess, prov, nota = apri_sessione(ort, "m.onnx", None, richiesto)
    assert prov == CPU and "nessuna scheda" in nota
    assert len(ort.chiamate) == 1 and sess.get_providers() == [CPU]  # the CPU session onnxruntime gave back is kept


def test_cuda_in_errore_ricade_su_cpu():
    ort = FintoOrt([CUDA, CPU], cuda="errore")
    sess, prov, nota = apri_sessione(ort, "m.onnx", None, "auto")
    assert prov == CPU and "libcudnn" in nota
    assert ort.chiamate[-1] == [CPU]


def test_cpu_forzata_non_tocca_la_gpu():
    ort = FintoOrt([CUDA, CPU])
    sess, prov, nota = apri_sessione(ort, "m.onnx", None, "cpu")
    assert prov == CPU and nota == "VOCE_PROVIDER=cpu"
    assert ort.chiamate == [[CPU]] and ort.preload == 0


def test_valore_da_ambiente(monkeypatch):
    monkeypatch.setenv("VOCE_PROVIDER", " CPU ")
    assert apri_sessione(FintoOrt([CUDA, CPU]), "m.onnx", None)[1] == CPU
    monkeypatch.setenv("VOCE_PROVIDER", "boh")  # unknown -> auto
    assert apri_sessione(FintoOrt([CUDA, CPU]), "m.onnx", None)[1] == CUDA
    monkeypatch.delenv("VOCE_PROVIDER")
    assert apri_sessione(FintoOrt([CUDA, CPU]), "m.onnx", None)[1] == CUDA
