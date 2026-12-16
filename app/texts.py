"""Customer wording (polite, plain, no promised arrival date)."""

T = {
    "en": {
        "refunded": "Hello, we have refunded {amount} for order {order}. It goes back to the card you paid with and may take a while to show on your statement. Thank you for your patience.",
        "changed_up": "Hello, we updated your request for order {order}. We refunded a further {extra}, so the total refunded is now {amount}. It goes back to the card you paid with and may take a while to show.",
        "changed_down": "Hello, for order {order} we have already refunded {amount}, which covers the new amount you asked for ({new}). Refunds already made are not taken back, so nothing changes.",
        "delayed": "Hello, your refund for order {order} is delayed. We have passed it on and it will be handled. Thank you for your patience.",
        "handoff": "Hello, a person will look at your request for order {order} and get back to you.",
    },
    "de": {
        "refunded": "Guten Tag, wir haben {amount} für Bestellung {order} erstattet. Der Betrag geht auf die verwendete Karte zurück und kann einige Zeit brauchen, bis er sichtbar wird. Danke für Ihre Geduld.",
        "changed_up": "Guten Tag, wir haben Ihre Anfrage zu Bestellung {order} angepasst und weitere {extra} erstattet. Insgesamt erstattet: {amount}. Der Betrag geht auf die verwendete Karte zurück und kann etwas dauern.",
        "changed_down": "Guten Tag, für Bestellung {order} haben wir bereits {amount} erstattet, was dem neuen Betrag entspricht oder darüber liegt. Bereits erstattete Beträge werden nicht zurückgefordert, daher ändert sich nichts.",
        "delayed": "Guten Tag, Ihre Erstattung für Bestellung {order} verzögert sich. Wir haben sie weitergegeben und kümmern uns darum. Danke für Ihre Geduld.",
        "handoff": "Guten Tag, eine Mitarbeiterin oder ein Mitarbeiter prüft Ihre Anfrage zu Bestellung {order} und meldet sich bei Ihnen.",
    },
    "fr": {
        "refunded": "Bonjour, nous avons remboursé {amount} pour la commande {order}. Le montant retourne sur la carte utilisée et peut mettre du temps à apparaître. Merci de votre patience.",
        "changed_up": "Bonjour, nous avons mis à jour votre demande pour la commande {order} et remboursé {extra} de plus. Total remboursé : {amount}. Le montant retourne sur la carte utilisée et peut mettre du temps à apparaître.",
        "changed_down": "Bonjour, pour la commande {order} nous avons déjà remboursé {amount}, ce qui couvre le nouveau montant. Un remboursement effectué n'est pas repris, rien ne change.",
        "delayed": "Bonjour, le remboursement de la commande {order} est retardé. Nous l'avons transmis et il sera traité. Merci de votre patience.",
        "handoff": "Bonjour, une personne va examiner votre demande pour la commande {order} et reviendra vers vous.",
    },
    "es": {
        "refunded": "Hola, hemos reembolsado {amount} del pedido {order}. Vuelve a la tarjeta con la que pagó y puede tardar en aparecer. Gracias por su paciencia.",
        "changed_up": "Hola, hemos actualizado su solicitud del pedido {order} y reembolsado {extra} más. Total reembolsado: {amount}. Vuelve a la tarjeta con la que pagó y puede tardar en aparecer.",
        "changed_down": "Hola, del pedido {order} ya hemos reembolsado {amount}, que cubre el nuevo importe. Los reembolsos ya hechos no se recuperan, así que nada cambia.",
        "delayed": "Hola, el reembolso del pedido {order} se ha retrasado. Lo hemos derivado y se gestionará. Gracias por su paciencia.",
        "handoff": "Hola, una persona revisará su solicitud del pedido {order} y se pondrá en contacto con usted.",
    },
}


def render(lang, kind, **kw):
    return T.get(lang, T["en"])[kind].format(**kw)
