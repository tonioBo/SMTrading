"""«Sensori del PC»: the Telegram alerts' state machine (pure). One alert per condition until it clears, a reminder at
most every 2 hours while it lasts, one «✅» when it clears."""

from datetime import UTC, datetime, timedelta

from smtrading.sensoripc import allarmi
from smtrading.sensoripc.lettura import Sensore

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
STEP = timedelta(minutes=5)


def s(ruolo, valore, *, id=None, tipo="Temperature", tipo_hw="cpu", etichetta="x", massimo=None, nascosto=False):
    return Sensore(id=id or f"/{ruolo}", hardware="hw", hardware_id="/hw", tipo_hw=tipo_hw, tipo=tipo, nome=ruolo,
                   etichetta=etichetta, unita="°C" if tipo == "Temperature" else "RPM", valore=valore, minimo=None,
                   massimo=valore if massimo is None else massimo, ruolo=ruolo, nascosto=nascosto)


def cpu(v):
    return s("cpu_package", v)


def fan(v, *, n=2, massimo=None):
    return s("ventola_case", v, id=f"/lpc/fan/{n}", tipo="Fan", tipo_hw="motherboard", etichetta=f"Ventola {n}",
             massimo=massimo)


def gpu(fan_rpm, load, temp=60.0):
    return [s("gpu_ventola", fan_rpm, id="/gpu/fan", tipo="Fan", tipo_hw="gpu", massimo=1500),
            s("gpu_carico", load, id="/gpu/load", tipo="Load", tipo_hw="gpu"),
            s("gpu_core", temp, id="/gpu/temp", tipo_hw="gpu")]


class Run:
    def __init__(self):
        self.state = allarmi.fresh_state()
        self.now = T0

    def __call__(self, sensori=None, errore=None, *, dt=STEP):
        out = allarmi.step(self.state, self.now, sensori, errore)
        self.now += dt
        return out


def texts(avvisi):
    return [a.testo for a in avvisi]


def test_hot_alerts_at_once_then_no_duplicate_then_recovery():
    run = Run()
    assert run([cpu(60)]) == []
    got = run([cpu(91)])
    assert texts(got) == ["🔥 Processore a 91 °C (soglia 90). Controlla il raffreddamento."]
    assert got[0].livello == "critical"
    assert run([cpu(92)]) == [] and run([cpu(85)]) == []  # still open: «attenzione» does not clear it
    got = run([cpu(70)])
    assert texts(got) == ["✅ Processore tornato a 70 °C."] and got[0].livello == "info"
    assert run([cpu(70)]) == []


def test_attention_needs_three_readings_and_escalates_to_hot():
    run = Run()
    assert run([cpu(82)]) == [] and run([cpu(83)]) == []
    assert run([cpu(60)]) == []  # the streak is broken
    assert run([cpu(82)]) == [] and run([cpu(83)]) == []
    got = run([cpu(84)])
    assert texts(got) == ["🌡️ Processore a 84 °C da 15 minuti (attenzione da 80 °C)."]
    assert got[0].livello == "warning"
    assert run([cpu(85)]) == []
    assert texts(run([cpu(90)])) == ["🔥 Processore a 90 °C (soglia 90). Controlla il raffreddamento."]
    assert run([cpu(91)]) == []


def test_recovery_needs_two_degrees_under_the_attention_threshold():
    run = Run()
    run([cpu(95)])
    assert run([cpu(79)]) == []
    assert texts(run([cpu(77)])) == ["✅ Processore tornato a 77 °C."]


def test_reminder_every_two_hours_while_it_lasts():
    run = Run()
    run([cpu(91)], dt=timedelta(hours=1))
    assert run([cpu(92)], dt=timedelta(minutes=59)) == []  # 1 h after the alert
    got = run([cpu(93)])  # 1 h 59 min
    assert got == []
    got = run([cpu(93)])  # 2 h 4 min
    assert texts(got) == ["⏰ Ancora: Processore a 93 °C (soglia 90), da 2 h 4 min."]
    assert run([cpu(93)]) == []  # the next one in 2 hours


def test_feminine_names_and_gpu_memory_threshold():
    run = Run()
    got = run([s("gpu_memoria", 101, tipo_hw="gpu")])
    assert texts(got) == ["🔥 Memoria della scheda video a 101 °C (soglia 100). Controlla il raffreddamento."]
    assert texts(run([s("gpu_memoria", 70, tipo_hw="gpu")])) == ["✅ Memoria della scheda video tornata a 70 °C."]


def test_disks_are_named_by_their_label_and_nonsense_readings_ignored():
    run = Run()
    disk = s("disco", 71, id="/ssd/1/t", tipo_hw="storage", etichetta="Disco 2")
    assert texts(run([disk])) == ["🔥 Disco 2 a 71 °C (soglia 70). Controlla il raffreddamento."]
    run2 = Run()
    assert run2([s("scheda_madre", 127, tipo_hw="motherboard", etichetta="Sensore 4")]) == []


def test_cpu_core_max_is_not_alerted_apart():
    run = Run()
    assert run([s("cpu_core_max", 95)]) == []


def test_case_fan_stopped_for_two_readings():
    run = Run()
    assert run([fan(1200)]) == []
    assert run([fan(0)]) == []
    got = run([fan(0)])
    assert texts(got) == ["🌀 Ventola 2 ferma (0 giri/min): prima girava. Controlla che non sia bloccata o scollegata."]
    assert got[0].livello == "critical"
    assert run([fan(0)]) == []
    assert texts(run([fan(1150)])) == ["✅ Ventola 2 di nuovo in funzione (1150 giri/min)."]


def test_a_fan_never_seen_spinning_is_never_alerted():
    run = Run()
    for _ in range(4):
        assert run([fan(0, n=5, massimo=0)]) == []


def test_a_hidden_fan_that_was_spinning_counts():
    """After a restart of LHM a dead fan reads 0 with max 0 (hidden): it was spinning before, so it is alerted."""
    run = Run()
    run([fan(1200)])
    run([fan(0, massimo=0)])
    assert len(run([fan(0, massimo=0)])) == 1


def test_gpu_fan_stopped_under_load_at_once_idle_is_normal():
    run = Run()
    assert run(gpu(1000, 90)) == []
    assert run(gpu(0, 5, 40)) == [] and run(gpu(0, 5, 40)) == []  # zero-RPM mode at idle: normal
    got = run(gpu(0, 92, 75))
    assert texts(got) == [("🌀 Ventola della scheda video ferma (0 giri/min) mentre la scheda lavora "
                          "(carico 92 %, 75 °C). Controlla subito.")]
    assert run(gpu(0, 95, 76)) == []
    assert texts(run(gpu(0, 3, 45))) == ["✅ Scheda video a riposo (carico 3 %): la ventola ferma ora è normale."]
    run(gpu(0, 92, 75))
    assert texts(run(gpu(1400, 92, 70))) == ["✅ Ventola della scheda video di nuovo in funzione (1400 giri/min)."]


def test_unreachable_for_three_readings_then_back():
    run = Run()
    run([cpu(60)])
    assert run(None, "ConnectError") == [] and run(None, "ConnectError") == []
    got = run(None, "ConnectError")
    assert texts(got) == [("⚠️ Non leggo più i sensori del PC da 15 minuti: LibreHardwareMonitor non risponde "
                          "(ConnectError). Controlla che sia aperto sul PC.")]
    assert got[0].livello == "warning"
    assert run(None, "ConnectError") == []
    assert texts(run([cpu(60)])) == ["✅ Sensori del PC di nuovo leggibili."]


def test_unreachable_streak_broken_by_a_good_reading():
    run = Run()
    run(None, "x")
    run(None, "x")
    run([cpu(60)])
    assert run(None, "x") == [] and run(None, "x") == []
    assert len(run(None, "x")) == 1


def test_unreachable_reminder_and_open_conditions_kept_while_blind():
    run = Run()
    run([cpu(95)])
    run(None, "x")  # T0 + 5 min: the first failure
    run(None, "x")
    assert len(run(None, "x", dt=timedelta(hours=1))) == 1
    assert run(None, "x", dt=timedelta(minutes=59)) == []
    got = run(None, "x")  # 1 h 59 min after the alert
    assert got == []
    got = run(None, "x")
    assert texts(got) == ["⏰ Ancora non leggo i sensori del PC, da 2 h 14 min."]
    assert "temp:/cpu_package" in run.state["aperti"]  # not resolved by a failed read


def test_state_is_plain_json_and_reloads():
    import json

    run = Run()
    run([cpu(91), fan(1200)])
    state = allarmi.load(json.loads(json.dumps(run.state)))
    assert allarmi.step(state, run.now, [cpu(92), fan(1200)], None) == []
    assert allarmi.load(None) == allarmi.fresh_state() and allarmi.load("x") == allarmi.fresh_state()


def test_compose_one_message_worst_level():
    avvisi = [allarmi.Avviso("a", "info", "✅ uno"), allarmi.Avviso("b", "critical", "🔥 due")]
    assert allarmi.componi(avvisi) == ("critical", "🖥️ Sensori del PC\n🔥 due\n✅ uno")
    assert allarmi.componi([]) is None
