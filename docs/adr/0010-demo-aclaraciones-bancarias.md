# ADR 0010: Demo de aclaraciones bancarias junto a la del spa

- **Estado:** Propuesta (rama `feat/demo-disputas-bancarias`)
- **Fecha:** 2026-12-15

## Contexto

Hace falta un caso de negocio para una entrevista: aclarar un cargo de tarjeta por teléfono. La demo del spa ya funciona y debe seguir disponible como respaldo.

## Opciones consideradas

1. **Cambiar el spa por el banco:** menos archivos, pero se pierde el respaldo.
2. **Generalizar el agente para varios negocios:** evita repetir el armado de la llamada, pero obliga a modificar código que ya funciona un día antes de usarlo.
3. **Paquete aparte `bank/` que reutiliza el audio, las métricas y el tope de duración (elegida).**

## Decisión

- El paquete `voice_ai_agent.bank` tiene sus datos, reglas, herramientas, prompt y página. Corre en el puerto 7861; el spa sigue en el 7860. Ningún archivo de `voice/` cambia.
- **Los candados están en el código de las herramientas, no en el prompt:** sin identidad verificada no hay datos ni casos; tres intentos fallidos bloquean la verificación; solo se puede reclamar un cargo ya consultado; abrir dos veces el mismo caso devuelve el mismo folio.
- La voz es Cartesia, con la voz configurada en `.env`. Deepgram Aura-2 (`aura-2-estrella-es`, español de México) queda de respaldo con `BANK_TTS=deepgram` o `scripts/demo_banco_respaldo.sh` (puerto 7871). Se agregó porque el 15 de diciembre se agotaron los créditos de Cartesia durante las pruebas (error `quota_exceeded`); ese mismo día Gael contrató el plan Pro.
- Si la identidad no coincide, el agente repite los tres datos como los entendió y pregunta si hay algo que corregir, sin decir cuál falló. Solo devuelve lo que la persona dijo, así que no ayuda a adivinar. Se agregó porque en una llamada real se transcribió tres veces 1980 en lugar de 1990 y nadie pudo notarlo.
- Cuando la persona repite el folio, `check_folio` compara en el código lo que transcribió el STT, porque el modelo también copia mal algunos dígitos (4 de 78). Antes lo hacía el modelo: en una llamada real, Deepgram transcribió bien el folio tres veces y el agente lo corrigió de todos modos. En la prueba por texto corrigió mal 15 de 40 folios correctos.
- Aura-2 empieza cada respuesta con 0.4 a 1.2 s de silencio; `LeadingSilenceTrimmer` lo quita antes de reproducir y de medir.
- El agente espera 0.5 s de silencio, no 0.2 s, antes de evaluar si la persona terminó: aquí se dictan datos con pausas. Cuesta unos 0.3 s por turno.
- `scripts/evaluar_banco.py` repite siete casos por texto y revisa en qué terminan.
- Las conversaciones se guardan solo en memoria, y los datos de identidad se ocultan en el registro de herramientas. La transcripción en pantalla sí muestra lo que se dice.

## Hechos verificados

[LTOSF, artículo 23](https://www.diputados.gob.mx/LeyesBiblio/pdf/LTOSF.pdf) (última reforma DOF 14-11-2025): el cliente tiene 90 días naturales para pedir la aclaración, la institución debe acusar recibo y tiene hasta 45 días para entregar el dictamen, o hasta 180 días naturales si la operación fue en el extranjero.

## Supuestos de la demo

- Verificar con nombre, últimos 4 dígitos y fecha de nacimiento. Un banco real usaría un segundo factor, por ejemplo una confirmación en su app.
- Tres intentos de identidad y revisión humana desde $20,000 MXN.
- El plazo de 90 días se cuenta desde la fecha del cargo, no desde la fecha de corte.
- La transferencia queda registrada con su resumen; el traspaso del audio a una persona es parte de F4.

## Qué se pierde

El armado de la llamada se repite en `bank/pipeline.py` y `voice/pipeline.py`. Si se agrega un tercer caso, conviene unificarlo.
