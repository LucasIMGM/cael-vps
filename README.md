# Cael

Assistente de voz em duas partes:

- **App no PC (`Cael.exe`)**: uma janelinha com uma onda. Escuta o microfone, toca a voz e faz
  as ações no computador (abrir programa, música, volume, status do PC, lembrete, anotar).
- **Servidor na VPS (Docker/Portainer)**: a parte pesada. Ouve o nome, transcreve, pensa
  (GPT-6 Luna), consulta as finanças e gera a voz (Kitten, voz **Rafael**).

PC e VPS conversam pelo **Tailscale**, sem nada aberto na internet.

## Como funciona

```
você fala ──> app (detector de fala, leve) ──> VPS: o nome "Cael" está aí?  (Whisper base, de graça)
                                                   │ não: descarta, nada sai da VPS
                                                   │ sim: onda verde; o resto vai sendo transcrito
                                                   ▼      AO VIVO na OpenAI (gpt-live-transcribe)
                                              GPT-6 Luna (+ ferramentas) ──> voz Rafael (Kitten) ──> app toca
```

- **Pode falar tudo de uma vez**: "Cael, abre o Spotify". Ou só "Cael", esperar a onda ficar
  verde e falar o pedido.
- **Janela de conversa**: depois que ele responde, por uns 7 s dá para continuar sem dizer o nome.
- **Interromper**: diga "Cael" enquanto ele fala. Ele para e escuta.
- **Reservas**: se a transcrição ao vivo falhar, usa o `gpt-transcribe` (áudio completo); se a
  OpenAI cair, o Whisper da própria VPS. Se o Kitten falhar, a voz do Edge.

| A onda | Quer dizer |
|---|---|
| parada, cinza | esperando você dizer "Cael" |
| **verde**, mexendo com a sua voz | reconheceu que é com ele e está gravando |
| roxa, pulsando | pensando |
| azul, mexendo com a voz dele | falando |
| verde clarinho, quase parada | pode continuar sem dizer o nome |
| vermelha | sem conexão com o servidor |

## 1. Servidor (Portainer)

O GitHub Actions publica a imagem `ghcr.io/lucasimgm/cael-vps` (privada). O registro `ghcr.io`
já está no seu Portainer (o mesmo das finanças).

1. **Stacks** → Add stack → nome **`cael`** → Web editor: cole o `docker-compose.yml`.
2. **Environment variables**:

   | Nome | Valor |
   |---|---|
   | `OPENAI_API_KEY` | sua chave da OpenAI |
   | `TOKEN_APP` | uma senha longa para o app (gere na VPS: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`) |
   | `FINANCAS_TOKEN` | o mesmo `TOKEN_AGAMEMNON` do stack `financas` |

3. **Deploy the stack**. Na primeira vez ele baixa o Whisper e o Kitten (uns 250 MB, ficam no volume).
   Acompanhe com `docker logs -f cael`.

O stack usa a rede `financas_default` para falar com as finanças. Se o deploy reclamar que ela
não existe, veja o nome certo com `docker network ls` e troque no compose.

**Acesso pelo PC (uma vez só, na VPS):**

```bash
sudo tailscale serve --bg --https=8444 8766
```

O endereço fica `https://srv1296961.tail811794.ts.net:8444` (o app usa `wss://.../ws`).

Teste no PC: `curl.exe https://srv1296961.tail811794.ts.net:8444/saude`

## 2. App no PC

1. No GitHub: **Actions** → a execução mais recente (verde) → **Artifacts** → baixe **Cael-app**.
2. Extraia numa pasta (ex.: `C:\Users\iKNEs\Cael`). Tem o `Cael.exe` e o `config.toml`.
3. No `config.toml`, em `[servidor]`, coloque `token = "..."` com o mesmo `TOKEN_APP` do stack.
4. **Feche o Agamêmnon antigo** (os dois escutando o mesmo microfone respondem juntos).
5. Abra o `Cael.exe`. Na primeira vez o Windows pode avisar "O Windows protegeu o computador"
   (o programa não tem assinatura digital): **Mais informações → Executar assim mesmo**.

O app grava um log em `cael-app.log`, na mesma pasta (inclui a lista de microfones, se precisar
escolher outro em `[audio] microfone`).

## Atualizações

Cada push na `main`: os testes rodam, a imagem nova é publicada e um `Cael.exe` novo aparece em
Artifacts. No Portainer, **Pull and redeploy** no stack `cael` (ou configure o webhook:
secret `PORTAINER_WEBHOOK_URL` no GitHub).

## Configuração

- **Servidor** (`servidor/config.toml`): nome e variações, modelos, janela de conversa, voz
  (`voz_kitten = "Rafael"`), modelo do cérebro. Mudou → commit → Pull and redeploy.
- **App** (`config.toml` ao lado do `Cael.exe`): endereço, token, microfone, sensibilidade,
  janela por cima, lista de programas que ele pode abrir.

## Custos (OpenAI)

- **Nome**: de graça (Whisper na VPS). Conversa sem o nome nunca sai da VPS.
- **Comando** (transcrição ao vivo): cerca de US$ 0,017 por minuto de fala, só depois do "Cael".
- **Cérebro** (GPT-6 Luna): centavos por dia; pesquisa na web cobra à parte.

## Testes

```bash
pip install fastapi "uvicorn[standard]" "websockets>=14" numpy tzdata
python tests/teste_servidor.py      # servidor pela rede, com OpenAI/Whisper/voz de mentira
python tests/teste_app.py           # app + servidor juntos (sem placa de som)
```

## Logs úteis

- VPS: `docker logs -f cael` mostra, a cada fala, o que o Whisper entendeu do nome, quanto
  demorou a transcrição e em quanto tempo ele começou a responder.
- PC: `cael-app.log`.
