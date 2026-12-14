from concurrent.futures import ThreadPoolExecutor
import pytest
from audit_log import AuditLogger


def populated(path):
    log = AuditLogger(str(path))
    for index in range(3):
        log.append("synthetic", {"sample": index})
    return log


@pytest.mark.parametrize("damage", ["middle", "tail", "unicode", "type", "partial", "blank"])
def test_damage_refuses_restart_and_preserves_evidence(tmp_path, damage):
    path = tmp_path / "audit.log"
    log = populated(path)
    data = path.read_bytes()
    modified = {"middle": data.replace(b'"sample": 1', b'"sample": 7'),
                "tail": data + b'{', "unicode": data + b'\xff\n',
                "type": data + b'[]\n', "partial": data[:-1], "blank": data+b'\n'}[damage]
    path.write_bytes(modified)
    assert not log.verify()["ok"]
    with pytest.raises(RuntimeError, match="audit"):
        AuditLogger(str(path))
    assert path.read_bytes() == modified


@pytest.mark.parametrize("loss", ["gone", "truncated", "shortened"])
def test_external_change_refuses_append(tmp_path, loss):
    path = tmp_path / "audit.log"
    log = populated(path)
    if loss == "gone":
        path.unlink()
    else:
        path.write_bytes(b"" if loss == "truncated" else path.read_bytes().splitlines()[0]+b"\n")
    with pytest.raises(RuntimeError, match="audit"):
        log.append("after", {})


def test_restart_and_threaded_append(tmp_path):
    path = tmp_path / "audit.log"
    populated(path)
    log = AuditLogger(str(path))
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: log.append("new", {"index": i}), range(12)))
    assert AuditLogger(str(path)).verify() == {"ok":True, "records":15}
