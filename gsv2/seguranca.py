import hashlib
import hmac
import secrets
import time


def gerar_hash(senha: str) -> str:
    sal = secrets.token_bytes(16)
    chave = hashlib.scrypt(senha.encode(), salt=sal, n=2 ** 14, r=8, p=1)
    return f'{sal.hex()}${chave.hex()}'


def conferir(senha: str, guardado: str) -> bool:
    sal, chave = guardado.split('$')
    nova = hashlib.scrypt(senha.encode(), salt=bytes.fromhex(sal), n=2 ** 14, r=8, p=1)
    return hmac.compare_digest(nova.hex(), chave)


class Tentativas:
    """Bloqueia por 15 minutos após 5 senhas erradas (memória do processo)."""

    def __init__(self, limite=5, janela=900):
        self.limite, self.janela, self.falhas = limite, janela, {}

    def bloqueado(self, chave) -> bool:
        agora = time.monotonic()
        recentes = [t for t in self.falhas.get(chave, []) if agora - t < self.janela]
        self.falhas[chave] = recentes
        return len(recentes) >= self.limite

    def falhou(self, chave):
        self.falhas.setdefault(chave, []).append(time.monotonic())

    def limpar(self, chave):
        self.falhas.pop(chave, None)
