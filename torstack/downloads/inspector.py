"""A triagem dos torrents: ao entrar e depois de acabar."""

from __future__ import annotations

from pathlib import Path

from torstack.downloads.qbittorrent import (
    TAG_ALLOWED,
    TAG_BLOCKED,
    TAG_CHECKING,
    TAG_WARNED,
    Qbit,
    Torrent,
    TorrentAction,
)
from torstack.downloads.safety import SafetyLevel, ScanState, Verdict, check_files, disguise, scan
from torstack.platform import notify


class Inspector:
    def __init__(self, qbit: Qbit, *, antivirus: bool, notify: bool) -> None:
        self.qbit = qbit
        self.antivirus = antivirus
        self.notify = notify
        # o que a triagem (ou o antivírus) disse de cada torrent
        self.verdicts: dict[str, Verdict] = {}

    def review(self, torrent: Torrent) -> None:
        """Um torrent acabado de adicionar: com a lista de ficheiros, arranca-o ou bloqueia-o."""
        files = self.qbit.files(torrent.hash)
        if not files:
            # um magnet parado não vai buscar os metadados; a stopCondition pára-o assim que chegam
            if torrent.state in ("stoppedDL", "pausedDL"):
                self.qbit.act(torrent.hash, TorrentAction.START)
            return
        # os metadados podem ter chegado depois da lista de torrents: até lá, o nome de um magnet é o hash
        torrent = self.qbit.torrent(torrent.hash)
        verdict = check_files(torrent.name, files)
        if verdict.level is SafetyLevel.RED:
            self.block(torrent, verdict)
            return
        if verdict.level is SafetyLevel.YELLOW:
            self.verdicts[torrent.hash] = verdict
            self.qbit.add_tag(torrent.hash, TAG_WARNED)
            print(f"aviso: {torrent.name}: {'; '.join(verdict.reasons)}", flush=True)
        self.qbit.act(torrent.hash, TorrentAction.START)
        # por último: se algo falhar antes, a próxima volta repete a triagem
        self.qbit.remove_tag(torrent.hash, TAG_CHECKING)

    def block(self, torrent: Torrent, verdict: Verdict) -> None:
        self.verdicts[torrent.hash] = verdict
        self.qbit.act(torrent.hash, TorrentAction.STOP)
        self.qbit.add_tag(torrent.hash, TAG_BLOCKED)
        self.qbit.remove_tag(torrent.hash, TAG_CHECKING)
        reasons = "; ".join(verdict.reasons)
        print(f"bloqueado: {torrent.name}: {reasons}", flush=True)
        if self.notify:
            notify("Download bloqueado", f"{torrent.name}\n{reasons}")

    def verdict_of(self, torrent: Torrent) -> Verdict:
        """O veredicto a mostrar; as etiquetas do qBittorrent mandam, a memória só guarda os motivos."""
        blocked = TAG_BLOCKED in torrent.tags
        if not blocked and TAG_WARNED not in torrent.tags:
            return Verdict()
        if (known := self.verdicts.get(torrent.hash)) is not None:
            return known
        # a app reiniciou: a lista de ficheiros volta a dizer porquê
        verdict = check_files(torrent.name, self.qbit.files(torrent.hash))
        if blocked and verdict.level is not SafetyLevel.RED:
            verdict = Verdict(SafetyLevel.RED, ("o conteúdo não passou na verificação (ver o log)",))
        self.verdicts[torrent.hash] = verdict
        return verdict

    def check_content(self, torrent: Torrent) -> Verdict:
        """Depois de acabar: a lista outra vez, ficheiros disfarçados e o antivírus."""
        files = [item for item in self.qbit.files(torrent.hash) if item.wanted]
        verdict = check_files(torrent.name, files)
        if verdict.level is SafetyLevel.RED and TAG_ALLOWED not in torrent.tags:
            return verdict
        root = Path(torrent.save_path)
        paths = [root / item.name for item in files]
        missing = [path.name for path in paths if not path.is_file()]
        if missing and root.is_dir():
            return Verdict(
                SafetyLevel.RED,
                (f"faltam ficheiros no disco (o antivírus pode tê-los apagado): {', '.join(missing[:3])}",),
            )
        fakes = [f"{path.name} é {what}" for path in paths if (what := disguise(path))]
        if fakes:
            return Verdict(SafetyLevel.RED, (f"ficheiros disfarçados: {', '.join(fakes[:3])}",))
        if not self.antivirus:
            return Verdict()
        # a pasta do torrent de uma vez; sem pasta própria, ficheiro a ficheiro (nunca os Downloads todos)
        content = Path(torrent.content_path)
        own_folder = torrent.content_path and content.is_dir() and content.resolve() != root.resolve()
        for target in [content] if own_folder else paths:
            result = scan(target)
            if result.state is ScanState.THREAT:
                return Verdict(SafetyLevel.RED, (f"o antivírus encontrou: {result.message}",))
            if result.state is ScanState.FAILED:
                print(f"antivírus: {torrent.name}: {result.message}", flush=True)
                break
        return Verdict()
