"""La liaison série réelle, sur un port en boucle de pyserial (pas d'UNO nécessaire)."""
import threading
import time

import pytest

from banc import link as link_module
from banc.config import Config
from banc.link import Link


def wait_for(condition, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_port_serie_de_bout_en_bout():
    link = Link()
    link.connect_serial("loop://", Config())
    try:
        # Ce qu'un UNO enverrait après son redémarrage à l'ouverture du port
        port = link._serial
        port.write(b"#READY,BancPuissance_UNO,2.0,115200\r\n")
        assert wait_for(lambda: link.stats.firmware == "2.0")
        # Le logiciel répond en envoyant ses réglages d'anti-rebond et RST
        assert wait_for(lambda: any("SET BB 2000" in line for line in link.parser.log_since(0)[0]))
        assert any("SET BR 8000" in line for line in link.parser.log_since(0)[0])
        port.write(b"#OK,RST\r\n")
        time.sleep(0.1)
        port.write(b"B,1000000\r\nB,1010000\r\nR,1020000\r\nS,1030000,2,1,0,0,0,2\r\n")
        assert wait_for(lambda: link.stats.received_r == 1)
        assert wait_for(lambda: link.stats.status_seen)
        b, r = link.store.tail(10)
        assert b.tolist() == [1000000, 1010000]
        assert r.tolist() == [1020000]
        assert link.stats.lost_link == 0
    finally:
        link.disconnect()
    assert not link.connected


def test_arduino_muet_signale():
    """Mauvais port ou firmware absent : le logiciel doit le dire, pas rester muet."""
    link = Link()
    link.connect_serial("loop://", Config())
    try:
        assert wait_for(lambda: "ne répond pas" in link.warning, timeout=8.0) or link.parser.pong.is_set()
    finally:
        link.disconnect()


def test_perte_du_port_en_cours_de_lecture():
    link = Link()
    link.connect_serial("loop://", Config())
    link._serial.close()
    assert wait_for(lambda: not link.connected)
    assert "Liaison perdue" in link.error
    link.disconnect()


def test_simulateur_applique_les_commandes():
    link = Link()
    link.connect_simulator(Config(blanking_bougie_us=1500, blanking_rouleau_us=5000))
    try:
        assert wait_for(lambda: link.stats.blanking_b == 1500 and link.stats.blanking_r == 5000)
        assert link.simulated
        link.virtual.play_run(idle_s=0.1, wot_s=2.0, coast_s=0.5)
        assert wait_for(lambda: link.stats.received_b > 20 and link.stats.received_r > 3)
    finally:
        link.disconnect()
    assert link.virtual is None


def test_reprise_apres_deconnexion():
    link = Link()
    config = Config()
    link.connect_simulator(config)
    assert wait_for(lambda: link.stats.firmware != "")
    link.disconnect()
    link.connect_simulator(config)
    assert wait_for(lambda: link.stats.firmware != "")
    assert link.connected
    link.disconnect()


class SlowPort:
    """Port dont l'ouverture ou la lecture traîne, et qui surveille qui le ferme."""

    def __init__(self, read_s=0.05):
        self.read_s, self.reading, self.writing = read_s, False, False
        self.closed_by, self.unsafe = "", False
        self.in_waiting = 0

    def read(self, _size):
        self.reading = True
        time.sleep(self.read_s)
        self.reading = False
        return b""

    def write(self, _data):
        self.writing = True
        time.sleep(0.05)
        self.writing = False

    def close(self):
        self.unsafe |= self.reading or self.writing
        self.closed_by = threading.current_thread().name


def test_the_port_is_never_closed_while_in_use(monkeypatch):
    ports = []
    monkeypatch.setattr(link_module.serial, "serial_for_url", lambda *a, **k: ports.append(SlowPort()) or ports[-1])
    link = Link()
    for _ in range(5):
        link.connect_serial("COM5", Config())
        writers = [threading.Thread(target=link.send, args=("PING",)) for _ in range(4)]
        for writer in writers:
            writer.start()
        time.sleep(0.02)
        link.disconnect()
        for writer in writers:
            writer.join()
    assert len(ports) == 5
    assert all(port.closed_by == "lecture-serie" and not port.unsafe for port in ports)


def test_a_driver_that_never_answers_does_not_freeze(monkeypatch):
    release, late, idle = threading.Event(), SlowPort(), []
    monkeypatch.setattr(link_module, "OPEN_TIMEOUT_S", 0.3)
    monkeypatch.setattr(link_module.serial, "serial_for_url", lambda *a, **k: release.wait(5) and late)
    link = Link()
    with pytest.raises(link_module.serial.SerialException, match="ne répond pas"):
        link.connect_serial("COM5", Config(), lambda: idle.append(1))
    assert len(idle) > 3 and not link.connected
    release.set()
    assert wait_for(lambda: late.closed_by), "un port ouvert trop tard doit être refermé"


def test_unexpected_read_error_is_a_lost_link(monkeypatch):
    port = SlowPort()
    port.read = lambda _size: None + 1
    monkeypatch.setattr(link_module.serial, "serial_for_url", lambda *a, **k: port)
    link = Link()
    link.connect_serial("COM5", Config())
    assert wait_for(lambda: not link.connected) and "Liaison perdue" in link.error
    link.disconnect()
