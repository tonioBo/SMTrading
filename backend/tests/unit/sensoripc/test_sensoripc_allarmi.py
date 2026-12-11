"""«Sensori del PC»: the Telegram alerts' state machine (pure). One alert per condition until it clears, a reminder at
most every 2 hours while it lasts, one «✅» when it clears. The waits are times (15 minutes of «attenzione» or of an
unreachable reader, 2 minutes of a stopped fan), whatever the job's interval: readings every minute here, every 5
minutes in the tests that say so."""

from datetime import UTC, datetime, timedelta

from smtrading.sensoripc import allarmi
from smtrading.sensoripc.lettura import Sensore

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
STEP = timedelta(minutes=1)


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


def test_attention_needs_fifteen_minutes_and_escalates_to_hot():
    run = Run()
    for _ in range(10):
        assert run([cpu(82)]) == []
    assert run([cpu(60)]) == []  # the streak is broken
    for _ in range(15):  # minutes 0 … 14 of the new streak
        assert run([cpu(82)]) == []
    got = run([cpu(84)])  # minute 15
    assert texts(got) == ["🌡️ Processore a 84 °C da 15 minuti (attenzione da 80 °C)."]
    assert got[0].livello == "warning"
    assert run([cpu(85)]) == []
    assert texts(run([cpu(90)])) == ["🔥 Processore a 90 °C (soglia 90). Controlla il raffreddamento."]
    assert run([cpu(91)]) == []


def test_attention_is_the_same_time_at_five_minute_readings():
    run = Run()
    for _ in range(3):  # 0, 5, 10 minutes
        assert run([cpu(82)], dt=timedelta(minutes=5)) == []
    assert texts(run([cpu(82)])) == ["🌡️ Processore a 82 °C da 15 minuti (attenzione da 80 °C)."]


def test_a_streak_across_a_gap_starts_again():
    """The worker down for half an hour: the first reading after it is not «15 minutes» of attention."""
    run = Run()
    run([cpu(82)], dt=timedelta(minutes=30))
    for _ in range(15):  # T0 + 30 min: a new streak, then a reading a minute
        assert run([cpu(82)]) == []
    assert len(run([cpu(82)])) == 1  # T0 + 45 min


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
    got = run([cpu(93)], dt=timedelta(minutes=4))  # 2 h
    assert texts(got) == ["⏰ Ancora: Processore a 93 °C (soglia 90), da 2 h."]
    assert run([cpu(93)]) == []  # 2 h 4 min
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


def test_case_fan_stopped_for_two_minutes():
    run = Run()
    assert run([fan(1200)]) == []
    assert run([fan(0)]) == []  # minute 0
    assert run([fan(0)]) == []  # minute 1
    got = run([fan(0)])  # minute 2
    assert texts(got) == ["🌀 Ventola 2 ferma (0 giri/min): prima girava. Controlla che non sia bloccata o scollegata."]
    assert got[0].livello == "critical"
    assert run([fan(0)]) == []
    assert texts(run([fan(1150)])) == ["✅ Ventola 2 di nuovo in funzione (1150 giri/min)."]


def test_case_fan_at_five_minute_readings_alerts_on_the_second_zero():
    run = Run()
    run([fan(1200)], dt=timedelta(minutes=5))
    assert run([fan(0)], dt=timedelta(minutes=5)) == []
    assert len(run([fan(0)])) == 1


def test_a_fan_spinning_again_resets_its_stop():
    run = Run()
    run([fan(1200)])
    run([fan(0)])
    run([fan(800)])
    assert run([fan(0)]) == [] and run([fan(0)]) == []
    assert len(run([fan(0)])) == 1


def test_a_fan_never_seen_spinning_is_never_alerted():
    run = Run()
    for _ in range(4):
        assert run([fan(0, n=5, massimo=0)]) == []


def test_a_hidden_fan_that_was_spinning_counts():
    """After a restart of LHM a dead fan reads 0 with max 0 (hidden): it was spinning before, so it is alerted."""
    run = Run()
    run([fan(1200)])
    run([fan(0, massimo=0)])
    run([fan(0, massimo=0)])
    assert len(run([fan(0, massimo=0)])) == 1


def test_gpu_fan_stopped_under_load_but_cool_is_zero_rpm_mode():
    """Owner 11/12, a false alarm at 22:36 (92 % load, 38 °C): the RTX keeps its fan stopped until about 50-60 °C
    even under load. Below GPU_FAN_HOT a stopped fan is never an alert."""
    run = Run()
    assert run(gpu(1000, 90)) == []
    for _ in range(10):
        assert run(gpu(0, 92, 38)) == []
    assert run(gpu(0, 5, 40)) == []  # idle: normal too


def test_gpu_fan_stopped_while_hot_for_two_minutes():
    run = Run()
    assert run(gpu(1000, 90, 55)) == []
    assert run(gpu(0, 92, 65)) == [] and run(gpu(0, 92, 65)) == []  # a fan about to start: not yet
    got = run(gpu(0, 92, 65))
    assert texts(got) == [("🌀 Ventola della scheda video ferma (0 giri/min) con la scheda a 65 °C (carico 92 %, "
                           "da 2 minuti). Controlla subito.")]
    assert got[0].livello == "critical"
    assert run(gpu(0, 95, 66)) == []
    assert texts(run(gpu(0, 30, 57))) == ["✅ Scheda video scesa a 57 °C: la ventola ferma ora è normale."]
    for _ in range(3):
        run(gpu(0, 92, 65))
    assert texts(run(gpu(1400, 92, 64))) == ["✅ Ventola della scheda video di nuovo in funzione (1400 giri/min)."]


def test_gpu_fan_hot_streak_restarts_once_cool():
    """A fan stopped while hot for one minute, then cool, then hot again: the two minutes start again."""
    run = Run()
    run(gpu(1000, 90, 55))
    assert run(gpu(0, 92, 65)) == [] and run(gpu(0, 92, 65)) == []
    assert run(gpu(0, 92, 45)) == []
    assert run(gpu(0, 92, 65)) == [] and run(gpu(0, 92, 65)) == []
    assert len(run(gpu(0, 92, 65))) == 1


def fail_for(run, minutes, errore="x"):
    """`minutes` failed readings, one a minute; what the last one told."""
    out = []
    for _ in range(minutes):
        out = run(None, errore)
        assert out == [] or _ == minutes - 1
    return out


def test_unreachable_for_fifteen_minutes_then_back():
    run = Run()
    run([cpu(60)])
    assert fail_for(run, 15, "ConnectError") == []  # minutes 0 … 14
    got = run(None, "ConnectError")  # minute 15
    assert texts(got) == [("⚠️ Non leggo più i sensori del PC da 15 minuti: LibreHardwareMonitor non risponde "
                          "(ConnectError). Controlla che sia aperto sul PC.")]
    assert got[0].livello == "warning"
    assert run(None, "ConnectError") == []
    assert texts(run([cpu(60)])) == ["✅ Sensori del PC di nuovo leggibili."]
    assert run.state["irraggiungibile"] == {}


def test_unreachable_at_five_minute_readings():
    run = Run()
    for _ in range(3):  # 0, 5, 10
        assert run(None, "x", dt=timedelta(minutes=5)) == []
    assert len(run(None, "x")) == 1  # 15


def test_unreachable_streak_broken_by_a_good_reading():
    run = Run()
    fail_for(run, 10)
    run([cpu(60)])
    assert fail_for(run, 15) == []
    assert len(run(None, "x")) == 1


def test_unreachable_reminder_and_open_conditions_kept_while_blind():
    run = Run()
    run([cpu(95)])
    fail_for(run, 15)  # from T0 + 1 min
    assert len(run(None, "x", dt=timedelta(hours=1))) == 1  # T0 + 16 min
    assert run(None, "x", dt=timedelta(minutes=59)) == []  # 1 h after the alert
    assert run(None, "x") == []  # 1 h 59 min
    got = run(None, "x")  # 2 h
    assert texts(got) == ["⏰ Ancora non leggo i sensori del PC, da 2 h 15 min."]
    assert "temp:/cpu_package" in run.state["aperti"]  # not resolved by a failed read


def test_state_is_plain_json_and_reloads():
    import json

    run = Run()
    run([cpu(91), fan(1200)])
    state = allarmi.load(json.loads(json.dumps(run.state)))
    assert allarmi.step(state, run.now, [cpu(92), fan(1200)], None) == []
    assert allarmi.load(None) == allarmi.fresh_state() and allarmi.load("x") == allarmi.fresh_state()


def test_an_old_reading_count_state_loads_as_empty_streaks():
    old = {"irraggiungibile": 2, "irraggiungibile_dal": "2026-12-11T11:50:00+00:00", "attenzione": {"temp:/a": 2},
           "zero": {"/f": 1}, "ventole_attive": ["/f"], "aperti": {}}
    state = allarmi.load(old)
    assert state == {**allarmi.fresh_state(), "ventole_attive": ["/f"]}
    assert allarmi.step(state, T0, [cpu(82)], None) == []
    assert state["attenzione"]["temp:/cpu_package"] == {"dal": T0.isoformat(), "visto": T0.isoformat()}


def test_compose_one_message_worst_level():
    avvisi = [allarmi.Avviso("a", "info", "✅ uno"), allarmi.Avviso("b", "critical", "🔥 due")]
    assert allarmi.componi(avvisi) == ("critical", "🖥️ Sensori del PC\n🔥 due\n✅ uno")
    assert allarmi.componi([]) is None
