# Parte 6 — Discovery con el cliente

El roleplay estaba previsto para la sesión en vivo. Dejo por escrito cómo lo
abordaría.

> Brief: "Hola, somos una empresa de retail. Tenemos Zendesk y queremos conectarlo
> con nuestro sistema de órdenes. Queremos que los agentes vean la información del
> pedido cuando abren un ticket y que cuando cierren el ticket le llegue algo al
> cliente. También queremos en el futuro que la IA ayude a responder preguntas de
> los clientes."

El brief trae tres pedidos distintos (visibilidad del pedido para el agente,
notificación al cierre, IA a futuro) y una ambigüedad a propósito: "que le llegue
algo". Mi forma de llevar la conversación:

1. Empezar por el negocio, no por la arquitectura: qué les duele hoy y qué número
   quieren mover (tiempo de manejo del ticket, CSAT, % de tickets de "¿dónde está
   mi pedido?"). Sin un objetivo medible no hay forma de saber si la integración
   funcionó.
2. Desambiguar "que le llegue algo": ¿un email de confirmación?, ¿una encuesta de
   satisfacción?, ¿con qué contenido y en qué idioma? — operan en México, Colombia
   y Chile.
3. Dimensionar: volumen de tickets, picos de temporada, expectativa de tiempos.
4. Inventario técnico: qué expone hoy la API de órdenes, cómo se autentica, si hay
   ambiente de pruebas y quién la mantiene.
5. Registrar el pedido de IA desde el minuto uno, con su timing real ("a futuro"),
   para que no se pierda ni infle el alcance inicial.
6. Cerrar con un playback de lo entendido y una propuesta por fases: primero el
   flujo de cierre → notificación + log (lo que más duele), después la visibilidad
   del pedido en el ticket, y la IA como fase posterior sobre la misma API ya
   integrada. Supuestos y riesgos por escrito antes de hablar de fechas.

La regla que sigo: no proponer servicios ni arquitectura en el minuto uno. Primero
el problema y el por qué ahora; la solución técnica sale sola cuando el problema
está bien planteado.
