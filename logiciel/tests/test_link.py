"""La liaison série réelle, sur un port en boucle de pyserial (pas d'UNO nécessaire)."""
import time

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
