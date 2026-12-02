(function () {
    "use strict";

    var raiz = document.querySelector("[data-pantalla]");
    if (!raiz || !window.Loteria) {
        return;
    }
    var L = window.Loteria;

    var urlEstado = raiz.getAttribute("data-state-url");
    var urlSala = raiz.getAttribute("data-room-url");
    var baseImg = raiz.getAttribute("data-img-base");
    var rutaUnirse = raiz.getAttribute("data-join-path");
    var TOTAL = 54;
    var HISTORIAL = 6;

    var q = function (sel) {
        return raiz.querySelector(sel);
    };
    var elJugadores = q("[data-jugadores]");
    var elFigura = q("[data-figura]");
    var faseEspera = q("[data-fase-espera]");
    var faseJuego = q("[data-fase-juego]");
    var elJoinUrl = q("[data-join-url]");
    var elLobby = q("[data-lobby]");
    var elLobbyVacio = q("[data-lobby-vacio]");
    var elCartaCaja = q("[data-carta-caja]");
    var elCartaImg = q("[data-carta-img]");
    var elCartaReverso = q("[data-carta-reverso]");
    var elOrden = q("[data-orden]");
    var elNombre = q("[data-nombre]");
    var elHistorial = q("[data-historial]");
    var elHistorialVacio = q("[data-historial-vacio]");
    var elProgreso = q("[data-progreso]");
    var elRestantes = q("[data-restantes]");
    var elFranja = q("[data-ganador-franja]");
    var elConexion = q("[data-conexion]");
    var elConfeti = q("[data-confeti]");
    var elVictoria = q("[data-victoria]");
    var elVictoriaTitulo = q("[data-victoria-titulo]");
    var elVictoriaNombre = q("[data-victoria-nombre]");
    var elVictoriaFigura = q("[data-victoria-figura]");
    var elVictoriaCerrar = q("[data-victoria-cerrar]");
    var elPantallaCompleta = q("[data-pantalla-completa]");

    var ultimaCartaId = null;
    var llaveHistorial = "";
    var ganadorMostrado = false;
    var primerEstado = true;
    var fallos = 0;
    var ultimaConsultaSala = 0;

    // Enlace corto para dictar o escribir: sin "https://".
    elJoinUrl.textContent = window.location.host + rutaUnirse;

    /* ---------- Sala de espera ---------- */

    function actualizarLobby() {
        var ahora = Date.now();
        if (ahora - ultimaConsultaSala < 3000) {
            return;
        }
        ultimaConsultaSala = ahora;
        fetch(urlSala, { headers: { Accept: "application/json" }, cache: "no-store" })
            .then(function (resp) {
                return resp.ok ? resp.json() : null;
            })
            .then(function (datos) {
                if (!datos || !Array.isArray(datos.players)) {
                    return;
                }
                // Set (y no un objeto): con un objeto, nombres como "constructor" o
                // "toString" ya existen como propiedad y se omitirían del lobby.
                var conocidos = new Set();
                Array.prototype.forEach.call(elLobby.children, function (li) {
                    conocidos.add(li.textContent);
                });
                // Solo se agregan los nuevos, para que cada uno "entre" con su animación.
                datos.players.forEach(function (nombre) {
                    if (!conocidos.has(nombre)) {
                        conocidos.add(nombre);
                        var li = document.createElement("li");
                        li.textContent = nombre;
                        elLobby.appendChild(li);
                    }
                });
                elLobbyVacio.hidden = datos.players.length > 0;
            })
            .catch(function () { });
    }

    /* ---------- Partida en juego ---------- */

    function celda(carta) {
        var li = document.createElement("li");
        var img = document.createElement("img");
        img.src = L.urlCarta(baseImg, carta.id);
        img.alt = carta.name;
        img.width = 560;
        img.height = 1003;
        img.loading = "lazy";
        var etiqueta = document.createElement("span");
        etiqueta.textContent = carta.name;
        li.appendChild(img);
        li.appendChild(etiqueta);
        return li;
    }

    function pintarJuego(datos) {
        var lista = datos.called_cards || [];
        var actual = datos.current_card;

        elOrden.textContent = "Carta " + lista.length + " de " + TOTAL;
        elProgreso.style.width = ((lista.length / TOTAL) * 100).toFixed(1) + "%";
        elRestantes.textContent =
            datos.remaining === 0 ? "Se cantaron todas" : datos.remaining + " por cantar";

        if (!actual) {
            elCartaImg.hidden = true;
            elCartaReverso.hidden = false;
            elNombre.textContent =
                datos.status === "en_juego" ? "¡Comienza la partida!" : "Sin cartas cantadas";
        } else {
            elNombre.textContent = actual.name;
            if (actual.id !== ultimaCartaId) {
                elCartaImg.src = L.urlCarta(baseImg, actual.id);
                elCartaImg.alt = actual.name;
                elCartaImg.hidden = false;
                elCartaReverso.hidden = true;
                if (!primerEstado && !L.reducirMovimiento()) {
                    elCartaCaja.classList.remove("entra");
                    void elCartaCaja.offsetWidth; // reinicia la animación
                    elCartaCaja.classList.add("entra");
                    elNombre.classList.remove("entra");
                    void elNombre.offsetWidth;
                    elNombre.classList.add("entra");
                }
                ultimaCartaId = actual.id;
            }
        }

        // Historial: las últimas cartas anteriores a la actual, la más reciente primero.
        var previas = lista.slice(0, -1).slice(-HISTORIAL).reverse();
        var llave = previas
            .map(function (c) {
                return c.id;
            })
            .join(",");
        if (llave !== llaveHistorial) {
            llaveHistorial = llave;
            elHistorial.textContent = "";
            previas.forEach(function (c) {
                elHistorial.appendChild(celda(c));
            });
            elHistorialVacio.hidden = previas.length > 0;
        }
    }

    /* ---------- Victoria ---------- */

    function armarTitulo(texto) {
        elVictoriaTitulo.textContent = "";
        elVictoriaTitulo.setAttribute("aria-label", texto);
        texto.split("").forEach(function (letra, i) {
            var s = document.createElement("span");
            s.setAttribute("aria-hidden", "true");
            s.textContent = letra;
            s.style.animationDelay = i * 0.09 + "s";
            elVictoriaTitulo.appendChild(s);
        });
    }

    function mostrarVictoria(ganador) {
        var figura = L.FIGURAS[ganador.figure] || ganador.figure;
        armarTitulo("¡LOTERÍA!");
        elVictoriaNombre.textContent = ganador.username;
        elVictoriaFigura.textContent = "con " + figura.toLowerCase();
        elVictoria.hidden = false;
        L.confeti.lanzar(elConfeti, 9000);
        elVictoriaCerrar.focus({ preventScroll: true });
    }

    function cerrarVictoria() {
        elVictoria.hidden = true;
        L.confeti.parar();
    }

    elVictoriaCerrar.addEventListener("click", cerrarVictoria);

    /* ---------- Render general ---------- */

    function render(datos) {
        elJugadores.textContent = String(datos.players);
        elFigura.textContent = L.FIGURAS[datos.figure] || datos.figure;

        var enEspera = datos.status === "espera";
        faseEspera.hidden = !enEspera;
        faseJuego.hidden = enEspera;

        if (enEspera) {
            actualizarLobby();
        } else {
            pintarJuego(datos);
        }

        if (datos.winner) {
            var w = datos.winner;
            elFranja.textContent =
                "🏆 Ganó " + w.username + " con " + (L.FIGURAS[w.figure] || w.figure).toLowerCase();
            elFranja.hidden = false;
            if (!ganadorMostrado) {
                ganadorMostrado = true;
                mostrarVictoria(w);
            }
        } else {
            elFranja.hidden = true;
        }

        primerEstado = false;
    }

    /* ---------- Conexión ---------- */

    function avisoConexion(texto) {
        elConexion.textContent = texto;
        elConexion.hidden = !texto;
    }

    L.pollear({
        url: urlEstado,
        intervalo: 1500,
        siempre: true, // el proyector no debe pausarse aunque la ventana pierda el foco
        onDatos: function (datos) {
            fallos = 0;
            avisoConexion("");
            render(datos);
        },
        onError: function (status) {
            fallos += 1;
            if (status === 404) {
                avisoConexion("No se encontró esta partida. Revisa el código.");
            } else if (fallos >= 2) {
                avisoConexion("Sin conexión con el servidor… reintentando");
            }
        },
    });

    /* ---------- Teclado y pantalla completa ---------- */

    function alternarPantallaCompleta() {
        try {
            if (document.fullscreenElement) {
                document.exitFullscreen();
            } else if (document.documentElement.requestFullscreen) {
                document.documentElement.requestFullscreen();
            }
        } catch (e) {
            // Algunos navegadores lo bloquean; el botón queda como intento.
        }
    }

    elPantallaCompleta.addEventListener("click", alternarPantallaCompleta);
    document.addEventListener("fullscreenchange", function () {
        raiz.classList.toggle("es-completa", !!document.fullscreenElement);
    });
    document.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && !elVictoria.hidden) {
            cerrarVictoria();
        } else if (ev.key === "f" || ev.key === "F") {
            alternarPantallaCompleta();
        }
    });
})();