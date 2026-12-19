# ADR 0003: Pipecat (Python) y `SmallWebRTCTransport` frente a LiveKit Agents

- **Estado:** Aceptada
- **Fecha:** 2026-12-13

## Contexto

Necesitamos un framework en Python para orquestar el pipeline de voz del Carril A, que corra localmente desde el navegador con el menor número de cuentas y servicios externos posibles.

## Opciones consideradas

1. **Pipecat (Python) con `SmallWebRTCTransport` (elegida):** pipeline explícito basado en *frames* (VAD → STT → Context → LLM → TTS) y transporte WebRTC peer-to-peer local sin infraestructura de terceros ([SmallWebRTCTransport](https://docs.pipecat.ai/api-reference/server/services/transport/small-webrtc)).
2. **LiveKit Agents (Python):** excelente soporte para salas multi-participante (SFU), telefonía SIP y supervisión en vivo, pero introduce un servidor LiveKit (local o cloud) y oculta más la mecánica del pipeline de frames.

## Decisión

Usar **Pipecat** con **`SmallWebRTCTransport`** para el Carril A en el navegador. En F4, la transferencia a humano se modelará transfiriendo el estado, la transcripción y el resumen estructurado a una vista web de "agente humano" (1:1), sin audio de 3 participantes.

## Por qué

- **Cero proveedores extra para el transporte:** `SmallWebRTCTransport` no requiere API keys ni cuentas externas en desarrollo local.
- **Pipeline transparente:** cada frame (audio, transcripción, texto, tool call, TTS) se observa y se mide directamente.
- **Transporte intercambiable:** si después se conecta telefonía (Twilio/Daily/Telnyx), solo cambia el transporte.

## Qué se pierde

- `SmallWebRTCTransport` es 1:1 (peer-to-peer): no soporta de forma nativa salas con 3+ participantes (ej. cliente + bot + supervisor escuchando en vivo en el mismo audio).
- En despliegues remotos tras NAT estrictos requeriría configurar STUN/TURN.

## Qué nos haría cambiar de opinión

- Que Gael necesite probar audio simultáneo multi-participante (ej. transferencia en caliente con susurro de supervisor o conferencia de 3 personas), en cuyo caso migraríamos el transporte a Daily o evaluaríamos LiveKit Agents.

## Desacuerdo entre Claude y Devin y resolución

- **Propuesta inicial de Claude:** elegir Pipecat por pipeline explícito y transporte intercambiable.
- **Matiz de Devin:** señalar que `SmallWebRTCTransport` es 1:1, por lo que F4 (transferencia a humano) debe transferir estado + resumen a una vista de agente humano en lugar de intentar meter audio de 3 personas sin SFU.
- **Resolución:** Claude aceptó el enfoque 1:1 para F4; queda documentado como límite conocido.
