"""herdr-ordem: ordem do Breno dada no console, entregue como turno de usuario marcado.

Limite assumido (decisao do Breno, 27/11/2026): todos os agents rodam com o mesmo usuario Unix, entao nao ha prova
forte de que quem rodou o comando foi o Breno, e o registro e gravavel por qualquer processo do usuario. As camadas
abaixo elevam o custo de forjar pela CLI e deixam rastro; nao sao assinatura. A saida diz isso (`proof_self_declared`).

Camadas: (1) ancestralidade nao descende de pane de agent e termina em terminal conhecido ou pane sem agent;
(2) TTY de controle; (3) desafio digitado de volta no TTY; (4) registro append-only com hash encadeado.

Identificadores e campos persistidos em ingles (regra motriz); mensagens de interface em portugues.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

SCHEMA = "herdr.ordem/1"
TERMINALS = {"foot", "footclient", "alacritty", "kitty", "ghostty", "wezterm-gui", "xterm", "konsole",
             "xfce4-terminal", "st"}
# O que pode ficar acima do terminal na cadeia (lancador de sessao). Qualquer outro processo acima dele recusa.
LAUNCHERS = {"systemd", "uwsm", "uwsm-app", "hyprland", "Hyprland", "start-hyprland", "sddm", "login"}
TEXT_LIMIT = 8000
LIMIT_NOTE = "registrada pelo herdr-ordem no console; o registro e gravavel por qualquer processo do usuario; nao e assinatura"
GENESIS = "0" * 64


class OrdemError(Exception):
    pass


class ReservationBusy(OrdemError):
    """Reserva do pane ocupada: nao e falha, e caixa nao livre agora."""


class AttemptInProgress(OrdemError):
    """Outra tentativa da mesma ordem esta viva."""


def state_dir():
    base = os.environ.get("HERDR_ORDEM_STATE") or os.path.join(os.path.expanduser("~"), ".local", "state", "herdr-ordem")
    return Path(base)


def _prepare(base):
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    (base / "decisions").mkdir(mode=0o700, exist_ok=True)
    st = base.lstat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise OrdemError("diretorio de estado inseguro (dono ou permissao)")
    return base


@contextmanager
def _lock(base):
    fd = os.open(base / "registry.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _canon(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _hash(prev, body):
    return hashlib.sha256((prev + _canon(body)).encode()).hexdigest()


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_entries(base):
    path = Path(base) / "registry.jsonl"
    if not path.exists():
        return []
    out = []
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise OrdemError("registro corrompido (UTF-8 invalido, gravacao interrompida?)") from exc
    for n, raw in enumerate(text.splitlines(), 1):
        try:
            out.append(json.loads(raw))
        except ValueError as exc:
            raise OrdemError(f"registro corrompido na linha {n}") from exc
    return out


def verify_chain(entries):
    prev = GENESIS
    for i, e in enumerate(entries, 1):
        body = {k: v for k, v in e.items() if k != "hash"}
        if e.get("prev") != prev or e.get("seq") != i or e.get("hash") != _hash(prev, body):
            raise OrdemError(f"cadeia do registro quebrada na entrada {i}")
        prev = e["hash"]
    return prev


def _append_locked(base, event, fields):
    entries = read_entries(base)
    prev = verify_chain(entries)
    body = {"schema": SCHEMA, "seq": len(entries) + 1, "ts": time.time(),
            "ts_iso": datetime.now().astimezone().isoformat(timespec="seconds"), "event": event, "prev": prev}
    body.update(fields)
    body["hash"] = _hash(prev, dict(body))
    path = base / "registry.jsonl"
    created = not path.exists()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        data = (_canon(body) + "\n").encode()
        view = memoryview(data)
        while view:  # escrita curta nao pode passar por gravada
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("escrita do registro interrompida")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    if created:
        _fsync_dir(base)
    return body


def append_event(base, event, **fields):
    """Acrescenta uma entrada ao registro, sob lock, depois de conferir a cadeia inteira."""
    base = _prepare(Path(base))
    with _lock(base):
        return _append_locked(base, event, fields)


# ---------------------------------------------------------------- prova de origem

def _proc_stat(pid):
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    rest = raw[raw.rindex(")") + 2:].split()
    return {"comm": raw[raw.index("(") + 1:raw.rindex(")")], "ppid": int(rest[1]), "tty_nr": int(rest[4])}


def _proc_exe_name(pid):
    try:
        return os.path.basename(os.readlink(f"/proc/{pid}/exe")).removesuffix(" (deleted)")
    except OSError:
        return None  # ilegivel: o ramo do terminal recusa


def ancestors(pid=None):
    pid = os.getpid() if pid is None else pid
    chain, seen = [], set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        s = _proc_stat(pid)
        if s is None:
            raise OrdemError("ancestralidade ilegivel")
        chain.append({"pid": pid, "comm": s["comm"], "tty_nr": s["tty_nr"]})
        pid = s["ppid"]
    return chain


def panes_inventory(api):
    """[(pane_id, has_agent, shell_pid)]. Formato inesperado ou pane de agent sem shell_pid recusa."""
    listing = api("pane", "list")
    panes = listing.get("panes") if isinstance(listing, dict) else None
    if not isinstance(panes, list):
        raise OrdemError("recusado: inventario de panes ilegivel")
    out = []
    for p in panes:
        if not isinstance(p, dict) or not isinstance(p.get("pane_id"), str):
            raise OrdemError("recusado: pane ilegivel no inventario")
        has_agent = bool(p.get("agent"))
        info = api("pane", "process-info", "--pane", p["pane_id"])
        info = info.get("process_info") if isinstance(info, dict) else None
        shell_pid = info.get("shell_pid") if isinstance(info, dict) else None
        if type(shell_pid) is not int or shell_pid <= 0:
            if has_agent:
                raise OrdemError(f"recusado: pane de agent {p['pane_id']} sem shell_pid observavel")
            shell_pid = None
        out.append((p["pane_id"], has_agent, shell_pid))
    return out


def caller_agent_pane(api, chain):
    """pane_id do agent em cuja arvore o processo roda, ou None."""
    pids = {c["pid"] for c in chain}
    for pane_id, has_agent, shell_pid in panes_inventory(api):
        if has_agent and shell_pid in pids:
            return pane_id
    return None


def prove_origin(api, chain=None, tty_ok=None, exe_name=_proc_exe_name):
    """Camadas 1 e 2. Devolve a prova coletada ou levanta OrdemError."""
    chain = ancestors() if chain is None else chain
    pids = {c["pid"] for c in chain}
    pane = None
    for pane_id, has_agent, shell_pid in panes_inventory(api):
        if shell_pid in pids:
            if has_agent:
                raise OrdemError(f"recusado: o comando roda dentro do pane do agent {pane_id}")
            pane = pane_id
    comms = [c["comm"] for c in chain]
    terminal = None
    for i, c in enumerate(chain):
        if c["comm"] in TERMINALS and exe_name(c["pid"]) == c["comm"] and \
                all(x["comm"] in LAUNCHERS for x in chain[i + 1:]):
            terminal = c["comm"]
            break
    if pane is None and terminal is None:
        raise OrdemError("recusado: a ancestralidade nao termina em pane sem agent nem em terminal conhecido")
    if tty_ok is None:
        tty_ok = bool(chain) and chain[0]["tty_nr"] != 0 and sys.stdin.isatty() and sys.stdout.isatty()
    if not tty_ok:
        raise OrdemError("recusado: sem TTY de controle interativo")
    return {"pane": pane, "terminal": terminal, "chain": comms[:12], "uid": os.getuid(), "tty": True}


def challenge(read, write, generate=None):
    """Camada 3: mostra um codigo e exige o mesmo codigo de volta. Nao ha opcao para pular."""
    code = generate() if generate else f"{secrets.randbelow(10**6):06d}"
    write(f"Confirme a ordem digitando o codigo {code}: ")
    if read().strip() != code:
        raise OrdemError("recusado: codigo de confirmacao incorreto")
    return True


# ---------------------------------------------------------------- ordem

def validate_text(text):
    if not text or not text.strip():
        raise OrdemError("texto vazio")
    if len(text) > TEXT_LIMIT:
        raise OrdemError(f"texto acima de {TEXT_LIMIT} caracteres")
    if "\x1b" in text or any(ord(c) < 32 and c not in "\n\t" for c in text):
        raise OrdemError("texto com caractere de controle")


def _config_dir():
    """Mesmo resolvedor do Herdr (config::config_dir, build de producao): XDG_CONFIG_HOME presente (mesmo vazio) manda;
    senao HOME/.config/herdr. Ambiente que o Herdr resolveria de forma dependente do cwd ou do temp recusa."""
    if "XDG_CONFIG_HOME" in os.environ:
        base = os.environ["XDG_CONFIG_HOME"]
        if not os.path.isabs(base):
            raise OrdemError("rota indeterminada: XDG_CONFIG_HOME vazio ou relativo")
        return os.path.join(base, "herdr")
    home = os.environ.get("HOME")
    if not home or not os.path.isabs(home):
        raise OrdemError("rota indeterminada: HOME ausente ou relativo")
    return os.path.join(home, ".config", "herdr")


def _valid_session_name(name):
    return bool(name) and len(name) <= 64 and name not in (".", "..") and \
        all(c.isascii() and (c.isalnum() or c in "._-") for c in name)


def effective_socket():
    """Socket efetivo do servidor, com a precedencia do Herdr (session.rs: active_api_socket_path)."""
    config = _config_dir()
    session = os.environ.get("HERDR_SESSION")
    if session:
        # o wrapper passa --session (explicito): o Herdr ignora o socket herdado. "default" e a sessao padrao, com o
        # socket direto no diretorio de configuracao; qualquer outro nome usa sessions/<nome>.
        if session == "default":
            return os.path.realpath(os.path.join(config, "herdr.sock"))
        if not _valid_session_name(session):
            raise OrdemError("rota indeterminada: nome de sessao invalido")
        return os.path.realpath(os.path.join(config, "sessions", session, "herdr.sock"))
    if "HERDR_SOCKET_PATH" in os.environ:  # presente e vazio NAO cai no padrao no Herdr: recusa
        explicit = os.environ["HERDR_SOCKET_PATH"]
        if not os.path.isabs(explicit):
            raise OrdemError("rota indeterminada: HERDR_SOCKET_PATH vazio ou relativo")
        return os.path.realpath(explicit)
    return os.path.realpath(os.path.join(config, "herdr.sock"))


def current_route():
    """Rota normalizada: console fora do Herdr e pane do Herdr chegam ao mesmo servidor com o mesmo valor."""
    return {"session": os.environ.get("HERDR_SESSION") or "", "socket": effective_socket()}  # session: so diagnostico


def same_route(recorded, now=None):
    """A identidade da rota e o socket efetivo; o nome da sessao e informacao de diagnostico."""
    now = now or current_route()
    return isinstance(recorded, dict) and recorded.get("socket") is not None and recorded["socket"] == now["socket"]


def target_record(info):
    """Vinculo completo do destinatario. Sem sessao provada nao ha identidade: Codex so a tem depois do 1o turno."""
    session = info.get("agent_session")
    value = session.get("value") if isinstance(session, dict) else None
    if not info.get("name") or not info.get("pane_id") or not isinstance(value, str) or not value:
        raise OrdemError("alvo sem identidade provada (nome, pane e sessao); espere o primeiro turno e emita de novo")
    return {"name": info["name"], "pane_id": info["pane_id"], "workspace_id": info.get("workspace_id"),
            "terminal_id": info.get("terminal_id"), "session": value, "route": current_route()}


def same_target(recorded, info):
    try:
        now = target_record(info)
    except OrdemError:
        return False
    keys = ("name", "pane_id", "workspace_id", "session")
    if recorded.get("terminal_id") is not None:
        keys += ("terminal_id",)
    return same_route(recorded.get("route"), now["route"]) and \
        all(recorded.get(k) is not None and recorded.get(k) == now.get(k) for k in keys)


def route_differs(recorded):
    return not same_route(recorded.get("route"))


def decision_name(agent, oid, now=None):
    now = now or datetime.now()
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", agent)
    return f"DECISAO-BRENO-{now:%Y%m%d-%H%M%S}-{safe}-{oid[:8]}.txt"


def marker(oid, path):
    return f"[ORDEM DO BRENO (console) id={oid} arquivo={path}; {LIMIT_NOTE}; confira com: herdr-ordem verify {oid}]"


def delivered_text(oid, path, text):
    return f"{marker(oid, path)}\n{text}"


def issue(base, target, text, *, prove, ask, now=None):
    """Prova a origem, confirma com o desafio, grava a decisao e a entrada 'issued'. Devolve (id, caminho).

    A CLI injeta `prove` e `ask` (camadas 1 a 3); chamadas diretas registram prova autodeclarada.
    """
    validate_text(text)
    proof = prove()
    ask()
    base = _prepare(Path(base))
    oid = str(uuid.uuid4())
    path = base / "decisions" / decision_name(target["name"], oid, now)
    body = (f"DECISAO-BRENO (console) - {datetime.now().astimezone().isoformat(timespec='seconds')}\n"
            f"id: {oid}\nalvo: {target['name']}\nfonte: console\nlimite: {LIMIT_NOTE}\n\nPalavras literais:\n{text}\n")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        _fsync_dir(path.parent)
        append_event(base, "issued", id=oid, target=target, file=str(path),
                     text_sha256=hashlib.sha256(text.encode()).hexdigest(), proof=proof)
    except BaseException:
        pointer_exists = True
        try:
            pointer_exists = any(e.get("id") == oid for e in read_entries(base))
        except OrdemError:
            pass  # registro ilegivel: preserva a decisao para diagnostico
        if not pointer_exists:
            try:
                path.unlink()
            except OSError:
                pass
        raise
    return oid, str(path)


def delivery_state(events):
    """'delivered', 'uncertain' (tentativa sem desfecho) ou 'pending' (nada enviado, ou recusa provada)."""
    state = "pending"
    for e in events:
        ev = e["event"]
        if ev == "delivered":
            return "delivered"
        if ev == "attempt":
            state = "uncertain"
        elif ev == "uncertain":
            state = "uncertain"
        elif ev in ("prompt_refused", "confirmed_not_arrived", "attempt_aborted"):
            state = "pending"
    return state


def events_of(entries, oid):
    events = [e for e in entries if e.get("id") == oid]
    issued = next((e for e in events if e["event"] == "issued"), None)
    return issued, events


@contextlib.contextmanager
def _order_lock(base, oid, blocking=False):
    """Trava por ordem, segurada da tentativa ate o desfecho: confirmar ou reentregar nao reabre uma tentativa viva."""
    base = _prepare(Path(base))
    fd = os.open(base / f"order-{oid[:8]}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise AttemptInProgress(f"ordem {oid}: ha uma tentativa em andamento; espere o desfecho") from exc
        yield
    finally:
        os.close(fd)


def _claim(base, oid):
    """Confere o estado e registra a tentativa na mesma secao critica: so uma entrega por vez chega ao prompt."""
    base = _prepare(Path(base))
    with _lock(base):
        entries = read_entries(base)
        verify_chain(entries)
        _, events = events_of(entries, oid)
        state = delivery_state(events)
        if state != "pending":
            raise OrdemError(f"ordem {oid} em estado {state}; nao envio de novo")
        return _append_locked(base, "attempt", {"id": oid})["seq"]


def last_attempt_seq(base, oid):
    """seq do ultimo 'attempt' da ordem (None se nao houve): a confirmacao manual se refere a ele."""
    entries = read_entries(base)
    verify_chain(entries)
    seqs = [e["seq"] for e in entries if e.get("id") == oid and e["event"] == "attempt"]
    return seqs[-1] if seqs else None


# Recusas do `herdr agent prompt` comprovadamente anteriores a qualquer entrada no pane. Qualquer outro codigo
# (timeout, agent_prompt_failed, desconhecido) pode ter chegado ao pane: fica incerto.
SAFE_REFUSALS = {"agent_blocked", "agent_not_found", "pane_not_found"}


def deliver(base, oid, target, text, can_send, resolve, prompt, wait=0, sleep=time.sleep, clock=time.monotonic,
            reserve=None):
    """Politica por codigo do can-send (chamado com --allow-working). Devolve o recibo.

    can_send(name) -> (code, doc); resolve(name) -> info atual; prompt(pane_id, text) -> (status, detail) com status
    'accepted', 'rejected' (so se o codigo estiver em SAFE_REFUSALS) ou 'unknown'; reserve(info) -> context manager da
    reserva compartilhada do pane (levanta OrdemError se ocupada).
    Codigos 1, 2, 3 (blocked) e 4: nunca digita, fica 'held'. 5: recusa. 0: entrega, uma vez so.
    """
    reserve = reserve or (lambda info: contextlib.nullcontext())
    name = target["name"]
    deadline = clock() + max(0, wait)

    def refused(reason, code=None, **extra):
        append_event(base, "refused", id=oid, can_send=code, reason=reason)
        return {"receipt": "refused", "id": oid, "target": name, "can_send_code": code, "reason": reason, **extra}

    def held(code):
        append_event(base, "held", id=oid, can_send=code)
        return {"receipt": "held", "id": oid, "target": name, "can_send_code": code,
                "message": "caixa do agent nao esta livre (rascunho, dialogo, bloqueado, reserva ocupada ou leitura falhou)",
                "next": f"herdr-ordem reentregar {oid}"}

    def guard():
        try:
            return can_send(name)
        except Exception:  # timeout ou falha de leitura: indeterminado, nao digita
            return 4, {}

    def abort_attempt(code):
        try:
            append_event(base, "attempt_aborted", id=oid, can_send=code)
            return True
        except Exception:
            return False  # sem o evento a ordem fica incerta: o chamador devolve recibo coerente

    while True:
        code, doc = guard()
        if code == 5:
            return refused("pane_is_shell", code, message="o pane virou shell; recrie o agent")
        if code == 0:
            try:
                with _order_lock(base, oid), reserve(target):  # reserva pelo vinculo registrado
                    code, doc = guard()  # guarda de novo, ja sob a reserva do pane
                    if code == 5:
                        return refused("pane_is_shell", code, message="o pane virou shell; recrie o agent")
                    if code == 0:
                        info = resolve(name)
                        if not same_target(target, info) or doc.get("pane") != target["pane_id"]:
                            reason = "route_changed" if route_differs(target) else "target_changed"
                            return refused(reason, code,
                                           message="o agent ou a rota mudou desde a emissao; emita uma ordem nova "
                                                   "(ou reentregue do mesmo servidor)")
                        seq = _claim(base, oid)
                        sent = False
                        try:
                            code, doc = guard()  # ultima guarda, depois de gravar a tentativa e antes do prompt
                            if code == 5:
                                if not abort_attempt(code):
                                    return _uncertain(oid, name, seq, "o pane virou shell, mas o aborto nao foi gravado; "
                                                                      "o transporte ficou sem chamada")
                                return refused("pane_is_shell", code, message="o pane virou shell; recrie o agent")
                            again = resolve(name) if code == 0 else None
                            if code == 0 and (not same_target(target, again) or doc.get("pane") != target["pane_id"]):
                                if not abort_attempt(code):
                                    return _uncertain(oid, name, seq, "a geracao mudou, mas o aborto nao foi gravado; "
                                                                      "o transporte ficou sem chamada")
                                return refused("target_changed", code,
                                               message="a geracao do agent mudou durante a guarda; emita uma ordem nova")
                            if code != 0:
                                if not abort_attempt(code):  # transitorio: volta a esperar se ainda ha prazo
                                    return _uncertain(oid, name, seq, "guarda recusou, mas o aborto nao foi gravado; "
                                                                      "o transporte ficou sem chamada")
                            else:
                                sent = True
                                try:
                                    status, detail = prompt(target["pane_id"], text, target)
                                except Exception as exc:  # timeout, falha de exec: a ordem pode ter chegado
                                    status, detail = "unknown", type(exc).__name__
                                if status == "accepted":
                                    append_event(base, "delivered", id=oid, can_send=code)
                                    return {"receipt": "submitted", "id": oid, "target": name, "can_send_code": code}
                                if status == "rejected":
                                    append_event(base, "prompt_refused", id=oid, detail=str(detail)[:200])
                                    return {"receipt": "refused", "id": oid, "target": name,
                                            "reason": f"prompt_refused:{detail}", "next": f"herdr-ordem reentregar {oid}"}
                                append_event(base, "uncertain", id=oid, detail=str(detail)[:200])
                                return _uncertain(oid, name, seq, "nao sei se a ordem chegou")
                        except Exception as exc:
                            if not sent:  # falha de leitura (inclui timeout da resolucao) antes de qualquer envio
                                if not abort_attempt(4):
                                    return _uncertain(oid, name, seq, f"leitura falhou ({type(exc).__name__}) e o aborto "
                                                                      "nao foi gravado; o transporte ficou sem chamada")
                                code = 4
                            else:
                                # o transporte ja foi chamado: falha de registro nao pode virar recusa nem perder o id
                                return _uncertain(oid, name, seq,
                                                  f"desfecho nao gravado ({type(exc).__name__}: {str(exc)[:80]})")
            except (ReservationBusy, AttemptInProgress):
                code = 3  # reserva ocupada ou outra tentativa viva: nao digita
        if clock() >= deadline:
            return held(code)
        sleep(2)


def _uncertain(oid, name, seq, why):
    return {"receipt": "uncertain", "id": oid, "target": name, "attempt_seq": seq,
            "message": f"{why}; olhe o pane antes de decidir; a tentativa continua registrada",
            "next": f"herdr-ordem reentregar {oid} --confirmo-nao-chegou {seq}"}


def confirm_not_arrived(base, oid, attempt_seq, by=None, still_bound=None):
    """So reabre a tentativa que o operador observou (`attempt_seq`), se ela ainda for a ultima, esteja incerta e nao
    esteja viva (a trava da ordem esta livre). Confirmacao desatualizada recusa e mostra a tentativa atual."""
    base = _prepare(Path(base))
    with _order_lock(base, oid):
        # o vinculo e conferido de novo depois do desafio, sob a trava da ordem e FORA da trava global do registro
        # (a chamada ao Herdr pode demorar e nao deve bloquear outras ordens nem o verify)
        if still_bound is not None and not still_bound():
            raise OrdemError("o agent ou a rota mudou durante a confirmacao; nada foi alterado")
        with _lock(base):
            return _confirm_locked(base, oid, attempt_seq, by)


def _confirm_locked(base, oid, attempt_seq, by):
    entries = read_entries(base)
    verify_chain(entries)
    _, events = events_of(entries, oid)
    if delivery_state(events) != "uncertain":
        raise OrdemError("a ordem nao esta incerta")
    current = [e["seq"] for e in entries if e.get("id") == oid and e["event"] == "attempt"]
    if not current or current[-1] != attempt_seq:
        raise OrdemError(f"confirmacao desatualizada: a tentativa atual e a de seq {current[-1] if current else None}; "
                         "olhe o pane e confirme de novo")
    _append_locked(base, "confirmed_not_arrived", {"id": oid, "by": by})


def verify(base, oid, caller_agent=None, by=None, record=True, caller_info=None):
    """Confere cadeia, registro da ordem e arquivo da decisao.

    `caller_agent`: nome do agent que verifica, se roda dentro de um pane de agent. Se diferir do alvo, `target_matches`
    sai False (ordem de outro agent nao vale para este).
    """
    base = Path(base)
    entries = read_entries(base)
    verify_chain(entries)
    issued, events = events_of(entries, oid)
    if issued is None:
        raise OrdemError("ordem nao encontrada no registro: tratar como relato, nao como ordem")
    path = Path(issued["file"])
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise OrdemError("arquivo da decisao ilegivel: ordem nao verificavel") from exc
    text = content.split("Palavras literais:\n", 1)[-1]
    text = text[:-1] if text.endswith("\n") else text
    if hashlib.sha256(text.encode()).hexdigest() != issued["text_sha256"]:
        raise OrdemError("texto da decisao nao confere com o registro: ordem adulterada")
    target_name = issued["target"]["name"]
    session_matches = None
    matches = None
    if caller_agent is not None:
        info = caller_info or {}
        recorded = issued["target"]
        session_matches = bool(recorded.get("session")) and info.get("session") == recorded["session"]
        # So e True com nome, pane, workspace e sessao do destinatario; outra geracao do mesmo papel nao herda a ordem.
        matches = bool(caller_agent == target_name and session_matches
                       and info.get("pane_id") == recorded.get("pane_id")
                       and info.get("workspace_id") == recorded.get("workspace_id")
                       and (recorded.get("terminal_id") is None or info.get("terminal_id") == recorded["terminal_id"])
                       and same_route(recorded.get("route")))
    if record:
        append_event(base, "verified", id=oid, by=by, caller_agent=caller_agent, target_matches=matches,
                     target_session_matches=session_matches)
    return {"registered": True, "proof_self_declared": True, "id": oid, "target": target_name,
            "target_matches": matches, "target_session_matches": session_matches, "issued_at": issued["ts_iso"], "text": text, "file": str(path),
            "registry": str(base / "registry.jsonl"), "proof": issued["proof"],
            "events": [e["event"] for e in events], "limit": LIMIT_NOTE}


def pending(base):
    entries = read_entries(base)
    verify_chain(entries)
    ids = []
    for e in entries:
        if e["event"] == "issued":
            ids.append(e["id"])
    out = []
    for oid in ids:
        issued, events = events_of(entries, oid)
        state = delivery_state(events)
        if state != "delivered":
            seqs = [e["seq"] for e in events if e["event"] == "attempt"]
            out.append({"id": oid, "target": issued["target"]["name"], "issued_at": issued["ts_iso"], "state": state,
                        "attempt_seq": seqs[-1] if state == "uncertain" and seqs else None})
    return out
