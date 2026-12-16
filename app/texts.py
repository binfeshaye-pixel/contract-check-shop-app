"""Customer wording (polite, plain, no promised arrival date)."""

T = {
    "en": {
        "refunded": "Hello, we have refunded {amount} for order {order} to the card you paid with. Thank you for your patience.",
        "already": "Hello, order {order} has already been refunded ({amount} so far), so we cannot refund it again. Thank you for understanding.",
        "ask": "Hello, we could not tell which amount you would like refunded for order {order}. Please reply with the exact amount.",
        "delayed": "Hello, your refund for order {order} is delayed. We have passed it on and it will be handled. Thank you for your patience.",
        "handoff": "Hello, we have passed your request for order {order} to the shop owner, who will get back to you.",
    },
    "de": {
        "refunded": "Guten Tag, wir haben {amount} für Bestellung {order} auf die verwendete Karte zurückerstattet. Vielen Dank für Ihre Geduld.",
        "already": "Guten Tag, Bestellung {order} wurde bereits erstattet ({amount}). Eine weitere Erstattung ist nicht möglich. Danke für Ihr Verständnis.",
        "ask": "Guten Tag, wir konnten nicht erkennen, welchen Betrag Sie für Bestellung {order} erstattet haben möchten. Bitte antworten Sie mit dem genauen Betrag.",
        "delayed": "Guten Tag, Ihre Erstattung für Bestellung {order} verzögert sich. Wir haben sie weitergegeben und kümmern uns darum. Danke für Ihre Geduld.",
        "handoff": "Guten Tag, wir haben Ihre Anfrage zu Bestellung {order} an den Inhaber weitergeleitet. Er meldet sich bei Ihnen.",
    },
    "fr": {
        "refunded": "Bonjour, nous avons remboursé {amount} pour la commande {order} sur la carte utilisée. Merci de votre patience.",
        "already": "Bonjour, la commande {order} a déjà été remboursée ({amount}). Nous ne pouvons pas la rembourser à nouveau. Merci de votre compréhension.",
        "ask": "Bonjour, nous n'avons pas pu déterminer le montant à rembourser pour la commande {order}. Merci de répondre avec le montant exact.",
        "delayed": "Bonjour, le remboursement de la commande {order} est retardé. Nous l'avons transmis et il sera traité. Merci de votre patience.",
        "handoff": "Bonjour, nous avons transmis votre demande pour la commande {order} au propriétaire, qui reviendra vers vous.",
    },
    "es": {
        "refunded": "Hola, hemos reembolsado {amount} del pedido {order} a la tarjeta con la que pagó. Gracias por su paciencia.",
        "already": "Hola, el pedido {order} ya fue reembolsado ({amount}), por lo que no podemos reembolsarlo de nuevo. Gracias por su comprensión.",
        "ask": "Hola, no pudimos saber qué importe desea que le reembolsemos del pedido {order}. Por favor, responda con el importe exacto.",
        "delayed": "Hola, el reembolso del pedido {order} se ha retrasado. Lo hemos derivado y se gestionará. Gracias por su paciencia.",
        "handoff": "Hola, hemos pasado su solicitud del pedido {order} al propietario, que se pondrá en contacto con usted.",
    },
}


def render(lang, kind, **kw):
    return T.get(lang, T["en"])[kind].format(**kw)
