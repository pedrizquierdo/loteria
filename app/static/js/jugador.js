/* Tablero del alumno en el celular (SCRUM-19).
 *
 * - Marcar / desmarcar cartas con el dedo (las marcas se guardan en el
 *   navegador para sobrevivir a una recarga).
 * - Consulta GET /api/games/<code>/state cada ~1.5 s: carta actual, estado de
 *   la partida y ganador.
 * - Botón "¡Lotería!": POST /api/games/<code>/claim. La victoria SOLO se
 *   celebra cuando el servidor responde valid: true, o cuando /state trae
 *   un ganador confirmado.
 */
(function () {
    "use strict";

    var raiz = document.querySelector("[data-juego]");
    if (!raiz || !window.Loteria) {
        return;
    }
    var L = window.Loteria;

    var codigo = raiz.getAttribute("data-game-code");
    var urlEstado = raiz.getAttribute("data-state-url");
    var urlClaim = raiz.getAttribute("data-claim-url");
    var urlUnirse = raiz.getAttribute("data-join-url");
    var baseImg = raiz.getAttribute("data-img-base");
    var tableroId = raiz.getAttribute("data-board-id");
    var jugador = raiz.getAttribute("data-player");
    var TOTAL = 54;
    var ENFRIAMIENTO_MS = 3000;
    var TIEMPO_RECLAMO_MS = 8000; // si el servidor no responde, el botón no se queda trabado

    var DESCRIPCIONES = {
        fila: "Completa cualquiera de las 4 líneas horizontales",
        columna: "Completa cualquiera de las 4 líneas verticales",
        diagonal: "Completa cualquiera de las 2 diagonales",
        cuatro_esquinas: "Marca las 4 esquinas del tablero",
        tablero_lleno: "Marca las 16 cartas de tu tablero",
    };

    var MENSAJES = {
        espera: "Ya estás dentro de la sala. Esperando a que el profesor inicie la partida…",
        en_juego: "¡La partida está en juego! Presta atención a las cartas que cante tu profesor.",
        terminada: "Esta partida ya terminó. Aquí puedes consultar tu tablero asignado.",
    };

    var q = function (sel) {
        return raiz.querySelector(sel);
    };
    var elPill = q("[data-estado-pill]");
    var elBanner = q("[data-banner]");
    var elFigura = q("[data-figura]");
    var elFiguraDesc = q("[data-figura-desc]");
    var elJugadores = q("[data-jugadores]");
    var elCantadaImg = q("[data-cantada-img]");
    var elCantadaVacia = q("[data-cantada-vacia]");
    var elCantadaNombre = q("[data-cantada-nombre]");
    var elCantadaOrden = q("[data-cantada-orden]");
    var elCantadaCaja = q(".cantada");
    var elTablero = q("[data-tablero]");
    var elBoton = q("[data-loteria]");
    var elBotonSub = q("[data-loteria-sub]");
    var elAviso = q("[data-aviso]");
    var elConfeti = q("[data-confeti]");
    var elVictoria = q("[data-victoria]");
    var elVictoriaIcono = q("[data-victoria-icono]");
    var elVictoriaTitulo = q("[data-victoria-titulo]");
    var elVictoriaTexto = q("[data-victoria-texto]");
    var elVictoriaCerrar = q("[data-victoria-cerrar]");
    var casillas = Array.prototype.slice.call(raiz.querySelectorAll(".casilla"));

    var estado = raiz.getAttribute("data-status");
    var figura = null;
    var cantadas = {}; // id de carta -> true
    var marcadas = {}; // id de carta -> true
    var ultimaCarta = null;
    var victoriaMostrada = false;
    var reclamando = false;
    var enfriando = false;
    var temporizadorAviso = null;
    var poller = null;
    var esObsoleto = L.filtroDeEstados();

    // fetch con tiempo límite: sin esto, una red caída deja el botón en
    // "Revisando tu tablero…" para siempre.
    function fetchConLimite(url, opciones, ms) {
        var control = typeof AbortController === "function" ? new AbortController() : null;
        var corte = control
            ? window.setTimeout(function () {
                control.abort();
            }, ms)
            : null;
        if (control) {
            opciones.signal = control.signal;
        }
        var limpiar = function () {
            if (corte) {
                window.clearTimeout(corte);
            }
        };
        return fetch(url, opciones).then(
            function (resp) {
                limpiar();
                return resp;
            },
            function (err) {
                limpiar();
                throw err;
            }
        );
    }

    /* ---------- Marcas guardadas en el navegador ---------- */

    var llave = "loteria:" + codigo + ":" + tableroId;

    function leerGuardadas() {
        try {
            var crudo = window.localStorage.getItem(llave);
            var lista = crudo ? JSON.parse(crudo) : [];
            return Array.isArray(lista) ? lista : [];
        } catch (e) {
            return [];
        }
    }

    function guardar() {
        try {
            window.localStorage.setItem(llave, JSON.stringify(Object.keys(marcadas).map(Number)));
        } catch (e) {
            // Modo privado o almacenamiento bloqueado: el juego sigue funcionando.
        }
    }

    function idDe(casilla) {
        return Number(casilla.getAttribute("data-card-id"));
    }

    function pintar(casilla) {
        var marcada = !!marcadas[idDe(casilla)];
        casilla.classList.toggle("is-marked", marcada);
        casilla.setAttribute("aria-pressed", marcada ? "true" : "false");
    }

    var propias = {};
    casillas.forEach(function (c) {
        propias[idDe(c)] = true;
        if (c.getAttribute("data-marked-server") === "1") {
            marcadas[idDe(c)] = true;
        }
    });
    leerGuardadas().forEach(function (id) {
        if (propias[id]) {
            marcadas[id] = true;
        }
    });
    casillas.forEach(pintar);

    // Si una imagen no carga, la casilla muestra el nombre de la carta.
    casillas.forEach(function (c) {
        var img = c.querySelector("img");
        if (img) {
            img.addEventListener("error", function () {
                c.classList.add("sin-imagen");
            });
        }
    });

    /* ---------- Avisos ---------- */

    function aviso(texto, enlace) {
        window.clearTimeout(temporizadorAviso);
        elAviso.textContent = texto;
        if (enlace) {
            elAviso.appendChild(document.createTextNode(" "));
            var a = document.createElement("a");
            a.href = enlace.href;
            a.textContent = enlace.texto;
            elAviso.appendChild(a);
        }
        elAviso.hidden = false;
        temporizadorAviso = window.setTimeout(quitarAviso, enlace ? 12000 : 6000);
    }

    function quitarAviso() {
        elAviso.hidden = true;
        elAviso.textContent = "";
    }

    function quitarAdvertencias() {
        casillas.forEach(function (c) {
            c.classList.remove("is-warn");
        });
    }

    /* ---------- Marcar cartas ---------- */

    elTablero.addEventListener("click", function (ev) {
        var casilla = ev.target.closest ? ev.target.closest(".casilla") : null;
        if (!casilla || !elTablero.contains(casilla)) {
            return;
        }
        if (estado !== "en_juego") {
            aviso(
                estado === "espera"
                    ? "Podrás marcar cartas cuando el profesor inicie la partida."
                    : "La partida ya terminó."
            );
            return;
        }
        var id = idDe(casilla);
        if (marcadas[id]) {
            delete marcadas[id];
        } else {
            marcadas[id] = true;
        }
        casilla.classList.remove("is-warn");
        pintar(casilla);
        guardar();
        if (navigator.vibrate) {
            navigator.vibrate(12);
        }
    });

    /* ---------- Pintar el estado que manda el servidor ---------- */

    function actualizarBoton() {
        var puede = estado === "en_juego" && !reclamando && !enfriando;
        elBoton.disabled = !puede;
        elBoton.classList.toggle("is-busy", reclamando);
        var sub;
        if (estado === "espera") {
            sub = "Esperando a que inicie la partida";
        } else if (estado === "terminada") {
            sub = "La partida terminó";
        } else if (reclamando) {
            sub = "Revisando tu tablero…";
        } else if (enfriando) {
            sub = "Espera un momento…";
        } else {
            sub = "Toca cuando completes: " + (L.FIGURAS[figura] || "la figura");
        }
        elBotonSub.textContent = sub;
    }

    function pintarCartaActual(datos) {
        var lista = datos.called_cards || [];
        var actual = datos.current_card;
        if (!actual) {
            elCantadaImg.hidden = true;
            elCantadaVacia.hidden = false;
            elCantadaNombre.textContent =
                estado === "en_juego" ? "Esperando la primera carta…" : "Aún no sale ninguna carta";
            elCantadaOrden.textContent = "";
            return;
        }
        var orden = lista.length ? lista[lista.length - 1].order : "";
        elCantadaNombre.textContent = actual.name;
        elCantadaOrden.textContent = "Carta " + orden + " de " + TOTAL;
        if (ultimaCarta !== actual.id) {
            elCantadaImg.src = L.urlCarta(baseImg, actual.id);
            elCantadaImg.alt = actual.name;
            elCantadaImg.hidden = false;
            elCantadaVacia.hidden = true;
            if (ultimaCarta !== null && !L.reducirMovimiento()) {
                elCantadaCaja.classList.remove("is-nueva");
                void elCantadaCaja.offsetWidth; // reinicia la animación
                elCantadaCaja.classList.add("is-nueva");
                if (navigator.vibrate) {
                    navigator.vibrate(40);
                }
            }
            ultimaCarta = actual.id;
        }
    }

    function textoGanador(w) {
        return w.username + " con " + (L.FIGURAS[w.figure] || w.figure).toLowerCase();
    }

    function renderEstado(datos) {
        if (esObsoleto(datos)) {
            return; // respuesta vieja que llegó tarde: no desharía la victoria ya mostrada
        }
        var previo = estado;
        estado = datos.status;
        figura = datos.figure;

        elPill.textContent = L.ESTADOS[estado] || estado;
        elPill.className = "status-pill status-" + estado;
        if (typeof datos.players === "number") {
            elJugadores.textContent = String(datos.players);
        }
        elFigura.textContent = L.FIGURAS[figura] || figura;
        if (DESCRIPCIONES[figura]) {
            elFiguraDesc.textContent = DESCRIPCIONES[figura];
        }

        elBanner.className = "status-banner status-banner-" + estado;
        elBanner.textContent =
            estado === "terminada" && datos.winner
                ? "Terminó la partida. Ganó " + textoGanador(datos.winner) + "."
                : MENSAJES[estado] || "";

        cantadas = {};
        (datos.called_cards || []).forEach(function (c) {
            cantadas[c.id] = true;
        });
        pintarCartaActual(datos);
        actualizarBoton();

        // Ganador confirmado por el servidor y visto en vivo (no al abrir la
        // página con la partida ya terminada).
        if (datos.winner && !victoriaMostrada && previo !== "terminada") {
            victoriaMostrada = true;
            var esMio = String(datos.winner.board_id) === String(tableroId);
            mostrarVictoria(
                esMio
                    ? { titulo: "¡Lotería!", texto: "¡Ganaste con " + (L.FIGURAS[datos.winner.figure] || "").toLowerCase() + "!", icono: "🎉", confeti: true }
                    : { titulo: "¡Lotería!", texto: "Ganó " + textoGanador(datos.winner) + ". La partida terminó.", icono: "🏆", confeti: false }
            );
        } else if (datos.winner) {
            victoriaMostrada = true;
        }
    }

    /* ---------- Victoria ---------- */

    function mostrarVictoria(opciones) {
        elVictoriaIcono.textContent = opciones.icono;
        elVictoriaTitulo.textContent = opciones.titulo;
        elVictoriaTexto.textContent = opciones.texto;
        elVictoria.hidden = false;
        elVictoria.classList.toggle("es-propia", !!opciones.confeti);
        if (opciones.confeti) {
            L.confeti.lanzar(elConfeti, 6000);
            if (navigator.vibrate) {
                navigator.vibrate([120, 60, 120, 60, 240]);
            }
        }
        elVictoriaCerrar.focus();
    }

    function cerrarVictoria() {
        elVictoria.hidden = true;
        L.confeti.parar();
        elBoton.focus({ preventScroll: true });
    }

    elVictoriaCerrar.addEventListener("click", cerrarVictoria);
    document.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && !elVictoria.hidden) {
            cerrarVictoria();
        }
    });

    /* ---------- Botón ¡Lotería! ---------- */

    function sacudirTablero() {
        if (L.reducirMovimiento()) {
            return;
        }
        elTablero.classList.remove("is-sacudida");
        void elTablero.offsetWidth;
        elTablero.classList.add("is-sacudida");
    }

    function iniciarEnfriamiento() {
        enfriando = true;
        actualizarBoton();
        window.setTimeout(function () {
            enfriando = false;
            actualizarBoton();
        }, ENFRIAMIENTO_MS);
    }

    // Después de un reclamo rechazado: ¿marcó cartas que aún no han salido?
    function explicarRechazo() {
        return fetchConLimite(
            urlEstado,
            { headers: { Accept: "application/json" }, cache: "no-store" },
            TIEMPO_RECLAMO_MS
        )
            .then(function (resp) {
                return resp.ok ? resp.json() : null;
            })
            .then(function (datos) {
                if (datos) {
                    renderEstado(datos);
                }
                var fuera = casillas.filter(function (c) {
                    return marcadas[idDe(c)] && !cantadas[idDe(c)];
                });
                if (fuera.length) {
                    fuera.forEach(function (c) {
                        c.classList.add("is-warn");
                    });
                    aviso(
                        "Tienes " +
                        (fuera.length === 1 ? "una carta marcada que todavía no sale" : fuera.length + " cartas marcadas que todavía no salen") +
                        " (en rojo). Quítale el frijol y vuelve a intentar."
                    );
                } else {
                    aviso("Todavía no completas la figura (" + (L.FIGURAS[figura] || "") + "). ¡Sigue jugando!");
                }
            })
            .catch(function () {
                aviso("Todavía no completas la figura. ¡Sigue jugando!");
            });
    }

    function cantarLoteria() {
        if (reclamando || enfriando || estado !== "en_juego") {
            return;
        }
        reclamando = true;
        quitarAdvertencias();
        quitarAviso();
        actualizarBoton();

        var rechazado = false;
        fetchConLimite(
            urlClaim,
            {
                method: "POST",
                headers: { "Content-Type": "application/json", Accept: "application/json" },
                credentials: "same-origin",
                body: JSON.stringify({ marcadas: Object.keys(marcadas).map(Number) }),
            },
            TIEMPO_RECLAMO_MS
        )
            .then(function (resp) {
                return resp.json().then(
                    function (d) {
                        return { status: resp.status, ok: resp.ok, d: d };
                    },
                    function () {
                        return { status: resp.status, ok: resp.ok, d: {} };
                    }
                );
            })
            .then(function (res) {
                if (res.status === 401) {
                    aviso("Se perdió tu sesión en esta sala. Vuelve a entrar con tu nombre para cantar Lotería.", {
                        href: urlUnirse,
                        texto: "Volver a entrar",
                    });
                    return;
                }
                if (!res.ok) {
                    aviso(res.d.error || "No se pudo revisar tu tablero. Intenta de nuevo.");
                    if (res.status === 409 && poller) {
                        poller.ahora(); // probablemente alguien ya ganó
                    }
                    return;
                }
                if (res.d.valid) {
                    victoriaMostrada = true;
                    renderEstado(res.d);
                    mostrarVictoria({
                        titulo: "¡Lotería!",
                        texto: "¡Ganaste con " + (L.FIGURAS[res.d.winner.figure] || "").toLowerCase() + "!",
                        icono: "🎉",
                        confeti: true,
                    });
                    return;
                }
                rechazado = true;
                sacudirTablero();
                if (navigator.vibrate) {
                    navigator.vibrate(200);
                }
                return explicarRechazo();
            })
            .catch(function (err) {
                if (err && err.name === "AbortError") {
                    // El servidor pudo haber registrado la victoria aunque la respuesta
                    // no llegó: se consulta el estado para no perderla.
                    aviso("El servidor tardó demasiado en responder. Revisando si tu Lotería quedó registrada…");
                    if (poller) {
                        poller.ahora();
                    }
                } else {
                    aviso("Sin conexión con el servidor. Intenta de nuevo.");
                }
            })
            .then(function () {
                reclamando = false;
                if (rechazado) {
                    iniciarEnfriamiento();
                } else {
                    actualizarBoton();
                }
            });
    }

    elBoton.addEventListener("click", cantarLoteria);

    /* ---------- Arranque ---------- */

    actualizarBoton();
    poller = L.pollear({
        url: urlEstado,
        intervalo: 1500,
        onDatos: function (datos) {
            renderEstado(datos);
        },
    });
})();