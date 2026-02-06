import socket
import threading
from dataclasses import dataclass, field
from typing import Dict, Set, Optional

HOST = "0.0.0.0"
PORT = 5000
ENC = "utf-8"
MAX_LINE = 8192
@dataclass
class ClientState:
    conn: socket.socket
    addr: tuple
    nickname: Optional[str] = None
    channels: Set[str] = field(default_factory=set)
class ChatServer:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.serversocket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.serversocket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.lock = threading.RLock()
        self.clients: Dict[socket.socket, ClientState] = {}
        self.nick_to_conn: Dict[str, socket.socket] = {}
        self.channels: Dict[str, Set[socket.socket]] = {}

    def start(self):
        self.serversocket.bind((self.host, self.port))
        self.serversocket.listen()
        print(f"[SERVER] Listening: {self.host}:{self.port}")
        try:
            while True:
                conn, addr = self.serversocket.accept()
                conn.settimeout(None)
                with self.lock:
                    self.clients[conn] = ClientState(conn=conn, addr=addr)
                print(f"[CONNECT] {addr} connected")
                threading.Thread(
                    target=self.handleclients,
                    args=(conn,),
                    daemon=True
                ).start()
        except KeyboardInterrupt:
            print("\n[SERVER] Shutting down...")
        finally:
            self.shutdown()

    def shutdown(self):
        with self.lock:
            for conn in list(self.clients.keys()):
                try:
                    conn.close()
                except Exception:
                    pass
            self.clients.clear()
            self.nick_to_conn.clear()
            self.channels.clear()
        try:
            self.serversocket.close()
        except Exception:
            pass

    def sendlines(self, conn: socket.socket, line: str):
        try:
            conn.sendall((line + "\n").encode(ENC))
        except Exception:
            self.disconnect(conn, reason="send_failed")

    def broadcastthechannel(self, channel: str, line: str, exclude: Optional[socket.socket] = None):
        with self.lock:
            targets = list(self.channels.get(channel, set()))
        for c in targets:
            if exclude is not None and c is exclude:
                continue
            self.sendlines(c, line)

    def disconnect(self, conn: socket.socket, reason: str = "disconnected"):
        with self.lock:
            st = self.clients.get(conn)
            if not st:
                try:
                    conn.close()
                except Exception:
                    pass
                return
            nick = st.nickname
            joined_channels = list(st.channels)
            for ch in joined_channels:
                conns = self.channels.get(ch)
                if conns and conn in conns:
                    conns.remove(conn)
                    if len(conns) == 0:
                        self.channels.pop(ch, None)
                st.channels.discard(ch)
            if nick and self.nick_to_conn.get(nick) is conn:
                self.nick_to_conn.pop(nick, None)
            self.clients.pop(conn, None)
        if nick:
            for ch in joined_channels:
                self.broadcastthechannel(ch, f"INFO {nick} left {ch}")
        try:
            conn.close()
        except Exception:
            pass
        print(f"[DISCONNECT] {st.addr} ({nick if nick else 'no-nick'}) reason={reason}")

    def handleclients(self, conn: socket.socket):
        self.sendlines(conn, "Set nickname with: NICK <name>")
        buffer = b""
        try:
            while True:
                data = conn.recv(4096)
                if not data:
                    self.disconnect(conn, reason="clientclosed")
                    return
                buffer += data
                if len(buffer) > MAX_LINE * 10:
                    self.sendlines(conn, "ERR inputtoolarge")
                    self.disconnect(conn, reason="inputtoolarge")
                    return
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    line = line.decode(ENC, errors="replace").strip()
                    if not line:
                        continue
                    self.processline(conn, line)
        except ConnectionResetError:
            self.disconnect(conn, reason="reset")
        except Exception:
            self.disconnect(conn, reason="error")

    def processline(self, conn: socket.socket, line: str):
        parts = line.split(" ", 1)
        cmd = parts[0].upper()
        rest = parts[1] if len(parts) > 1 else ""
        if cmd == "NICK":
            self.commandnick(conn, rest.strip())
        elif cmd == "JOIN":
            self.commandjoin(conn, rest.strip())
        elif cmd == "LEAVE":
            self.commandleave(conn, rest.strip())
        elif cmd == "MSG":
            self.commandmessage(conn, rest)
        elif cmd == "PM":
            self.commandpm(conn, rest)
        elif cmd == "LIST":
            self.commandlist(conn)
        elif cmd == "WHO":
            self.commandwho(conn, rest.strip())
        elif cmd == "QUIT":
            self.sendlines(conn, "OK bye")
            self.disconnect(conn, reason="quit")
        else:
            self.sendlines(conn, "ERR unknown_command")

    def requirenickname(self, conn: socket.socket) -> Optional[str]:
        with self.lock:
            st = self.clients.get(conn)
            nick = st.nickname if st else None
        if not nick:
            self.sendlines(conn, "ERR setnickfirst")
        return nick

    def commandnick(self, conn: socket.socket, name: str):
        if not name or " " in name:
            self.sendlines(conn, "ERR invalidnickname")
            return
        if len(name) > 20:
            self.sendlines(conn, "ERR nicknametoolong")
            return
        with self.lock:
            st = self.clients.get(conn)
            if not st:
                return
            if name in self.nick_to_conn and self.nick_to_conn[name] is not conn:
                self.sendlines(conn, "ERR nicknametaken")
                return
            old = st.nickname
            if old and self.nick_to_conn.get(old) is conn:
                self.nick_to_conn.pop(old, None)
            st.nickname = name
            self.nick_to_conn[name] = conn
        if old and old != name:
            with self.lock:
                chans = list(self.clients[conn].channels)
            for ch in chans:
                self.broadcastthechannel(ch, f"INFO {old} is now known as {name}")
        self.sendlines(conn, f"OK nickset {name}")

    def commandjoin(self, conn: socket.socket, channel: str):
        nick = self.requirenickname(conn)
        if not nick:
            return
        if not channel or " " in channel:
            self.sendlines(conn, "ERR invalidchannel")
            return
        if len(channel) > 30:
            self.sendlines(conn, "ERR channeltoolong")
            return
        with self.lock:
            st = self.clients.get(conn)
            if not st:
                return
            self.channels.setdefault(channel, set()).add(conn)
            st.channels.add(channel)
        self.sendlines(conn, f"OK joined {channel}")
        self.broadcastthechannel(channel, f"INFO {nick} joined {channel}", exclude=conn)

    def commandleave(self, conn: socket.socket, channel: str):
        nick = self.requirenickname(conn)
        if not nick:
            return
        if not channel:
            self.sendlines(conn, "ERR missingchannel")
            return
        removed = False
        with self.lock:
            st = self.clients.get(conn)
            if not st:
                return
            if channel in st.channels:
                st.channels.remove(channel)
                conns = self.channels.get(channel)
                if conns and conn in conns:
                    conns.remove(conn)
                    removed = True
                    if len(conns) == 0:
                        self.channels.pop(channel, None)
        if not removed:
            self.sendlines(conn, "ERR notinchannel")
            return
        self.sendlines(conn, f"OK left {channel}")
        self.broadcastthechannel(channel, f"INFO {nick} left {channel}", exclude=conn)

    def commandmessage(self, conn: socket.socket, rest: str):
        nick = self.requirenickname(conn)
        if not nick:
            return
        if not rest.strip():
            self.sendlines(conn, "ERR usage MSG <channel> <text>")
            return
        parts = rest.split(" ", 1)
        if len(parts) < 2:
            self.sendlines(conn, "ERR usage MSG <channel> <text>")
            return
        channel, text = parts[0].strip(), parts[1].strip()
        if not text:
            self.sendlines(conn, "ERR emptymessage")
            return
        with self.lock:
            st = self.clients.get(conn)
            if not st or channel not in st.channels:
                self.sendlines(conn, "ERR notinchannel")
                return
        self.broadcastthechannel(channel, f"CHMSG {channel} {nick} {text}")

    def commandpm(self, conn: socket.socket, rest: str):
        nick = self.requirenickname(conn)
        if not nick:
            return
        parts = rest.split(" ", 1)
        if len(parts) < 2:
            self.sendlines(conn, "ERR usage PM <nickname> <text>")
            return
        target_nick = parts[0].strip()
        text = parts[1].strip()
        if not target_nick or not text:
            self.sendlines(conn, "ERR usage PM <nickname> <text>")
            return
        with self.lock:
            target_conn = self.nick_to_conn.get(target_nick)
        if not target_conn:
            self.sendlines(conn, "ERR usernotfound")
            return
        self.sendlines(target_conn, f"PMMSG {nick} {text}")
        self.sendlines(conn, f"OK pmsent {target_nick}")

    def commandlist(self, conn: socket.socket):
        nick = self.requirenickname(conn)
        if not nick:
            return
        with self.lock:
            chans = sorted(self.channels.keys())
        if not chans:
            self.sendlines(conn, "OK channels none")
            return
        self.sendlines(conn, "OK channels " + " ".join(chans))

    def commandwho(self, conn: socket.socket, channel: str):
        nick = self.requirenickname(conn)
        if not nick:
            return
        if not channel:
            self.sendlines(conn, "ERR usage WHO <channel>")
            return
        with self.lock:
            conns = self.channels.get(channel, set()).copy()
            nicks = []
            for c in conns:
                st = self.clients.get(c)
                if st and st.nickname:
                    nicks.append(st.nickname)
        if not nicks:
            self.sendlines(conn, f"OK who {channel} none")
        else:
            self.sendlines(conn, f"OK who {channel} " + " ".join(sorted(nicks)))

if __name__ == "__main__":
    ChatServer(HOST, PORT).start()
