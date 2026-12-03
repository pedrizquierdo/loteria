(function () {
    "use strict";

    var FIGURAS = {
        fila: "Fila",
        columna: "Columna",
        diagonal: "Diagonal",
        cuatro_esquinas: "Cuatro esquinas",
        tablero_lleno: "Tablero lleno",
    };

    var ESTADOS = {
        espera: "En espera",
        en_juego: "En juego",
        terminada: "Terminada",
    };

    function urlCarta(base, id) {
        return base + String(id) + ".webp";
    }

    function reducirMovimiento() {
        return (
            window.matchMedia &&
            window.matchMedia("(prefers-reduced-motion: reduce)").matches
        );
    }

    /* ---------- Respuestas de /state que llegan tarde ---------- */

    // Una consulta lanzada antes de la victoria puede responder DESPUÉS de que
    // la pantalla ya mostró al ganador, y devolver "en juego, sin ganador". Este
    // filtro las descarta: una vez que la partida se vio terminada, solo se
    // aceptan estados terminados, y el número de cartas cantadas nunca baja.
    function filtroDeEstados() {
        var maxCantadas = -1;
        var cerrada = false;
        return function esObsoleto(datos) {
            var cantadas = (datos.called_cards || []).length;
            if (cerrada && datos.status !== "terminada") {
                return true;
            }
            if (cantadas < maxCantadas) {
                return true;
            }
            maxCantadas = cantadas;
            if (datos.status === "terminada" || datos.winner) {
                cerrada = true;
            }
            return false;
        };
    }

    /* ---------- Consulta periódica de /state ---------- */

    function pollear(opciones) {
        var intervalo = opciones.intervalo || 1500;
        var intervaloMax = opciones.intervaloMax || 5000;
        var espera = intervalo;
        var temporizador = null;
        var enVuelo = false;
        var detenido = false;

        function programar(ms) {
            window.clearTimeout(temporizador);
            if (!detenido) {
                temporizador = window.setTimeout(ciclo, ms);
            }
        }

        function ciclo() {
            if (detenido) {
                return;
            }
            if (document.hidden && !opciones.siempre) {
                // Pestaña oculta: no gastamos red; al volver se consulta de inmediato.
                programar(intervalo);
                return;
            }
            if (enVuelo) {
                programar(intervalo);
                return;
            }
            enVuelo = true;
            var control = typeof AbortController === "function" ? new AbortController() : null;
            var corte = control
                ? window.setTimeout(function () {
                    control.abort();
                }, 6000)
                : null;

            fetch(opciones.url, {
                headers: { Accept: "application/json" },
                cache: "no-store",
                credentials: "same-origin",
                signal: control ? control.signal : undefined,
            })
                .then(function (resp) {
                    return resp.json().then(
                        function (datos) {
                            return { ok: resp.ok, status: resp.status, datos: datos };
                        },
                        function () {
                            return { ok: false, status: resp.status, datos: null };
                        }
                    );
                })
                .then(function (res) {
                    if (res.ok && res.datos) {
                        espera = intervalo;
                        opciones.onDatos(res.datos);
                    } else {
                        // 404 y similares no se arreglan solos: avisamos y seguimos con calma.
                        espera = Math.min(espera * 2, intervaloMax);
                        if (opciones.onError) {
                            opciones.onError(res.status || 0, res.datos);
                        }
                    }
                })
                .catch(function () {
                    espera = Math.min(espera * 2, intervaloMax);
                    if (opciones.onError) {
                        opciones.onError(0, null);
                    }
                })
                .then(function () {
                    if (corte) {
                        window.clearTimeout(corte);
                    }
                    enVuelo = false;
                    programar(espera);
                });
        }

        document.addEventListener("visibilitychange", function () {
            if (!document.hidden) {
                programar(0);
            }
        });
        window.addEventListener("online", function () {
            programar(0);
        });

        programar(0);

        return {
            ahora: function () {
                programar(0);
            },
            detener: function () {
                detenido = true;
                window.clearTimeout(temporizador);
            },
        };
    }

    /* ---------- Confeti ---------- */

    var COLORES = ["#c6362b", "#e5a00d", "#0e7c7b", "#2d4a8a", "#ffffff", "#f06a8d"];

    var confeti = (function () {
        var lienzo = null;
        var ctx = null;
        var particulas = [];
        var cuadro = 0;
        var fin = 0;
        var ancho = 0;
        var alto = 0;

        function ajustar() {
            if (!lienzo) {
                return;
            }
            var dpr = Math.min(window.devicePixelRatio || 1, 2);
            ancho = window.innerWidth;
            alto = window.innerHeight;
            lienzo.width = Math.floor(ancho * dpr);
            lienzo.height = Math.floor(alto * dpr);
            lienzo.style.width = ancho + "px";
            lienzo.style.height = alto + "px";
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        }

        function nueva(x, y, fuerza) {
            var angulo = (Math.random() * Math.PI) / 1.2 + Math.PI / 12; // abanico hacia arriba
            var vel = (0.55 + Math.random() * 0.6) * fuerza;
            return {
                x: x,
                y: y,
                vx: Math.cos(angulo) * vel * (Math.random() < 0.5 ? -1 : 1),
                vy: -Math.sin(angulo) * vel,
                w: 6 + Math.random() * 8,
                h: 10 + Math.random() * 10,
                giro: Math.random() * Math.PI * 2,
                vgiro: (Math.random() - 0.5) * 0.35,
                color: COLORES[Math.floor(Math.random() * COLORES.length)],
                vida: 0,
            };
        }

        function rafaga(cantidad) {
            var fuerza = Math.max(10, Math.min(ancho, alto) / 42);
            for (var i = 0; i < cantidad; i++) {
                // Dos cañones, uno por esquina inferior, como en un festejo.
                particulas.push(nueva(i % 2 ? 0 : ancho, alto, fuerza * 1.5));
            }
        }

        function dibujar(ahora) {
            ctx.clearRect(0, 0, ancho, alto);
            if (ahora < fin && particulas.length < 400) {
                rafaga(6);
            }
            for (var i = particulas.length - 1; i >= 0; i--) {
                var p = particulas[i];
                p.vida += 1;
                p.vy += 0.28; // gravedad
                p.vx *= 0.995;
                p.x += p.vx;
                p.y += p.vy;
                p.giro += p.vgiro;
                if (p.y > alto + 40) {
                    particulas.splice(i, 1);
                    continue;
                }
                ctx.save();
                ctx.translate(p.x, p.y);
                ctx.rotate(p.giro);
                ctx.fillStyle = p.color;
                ctx.globalAlpha = Math.max(0, Math.min(1, 1.4 - p.vida / 260));
                ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h);
                ctx.restore();
            }
            if (ahora < fin || particulas.length) {
                cuadro = window.requestAnimationFrame(dibujar);
            } else {
                parar();
            }
        }

        function lanzar(canvas, duracionMs) {
            if (!canvas || !canvas.getContext) {
                return;
            }
            parar();
            lienzo = canvas;
            ctx = lienzo.getContext("2d");
            ajustar();
            window.addEventListener("resize", ajustar);
            lienzo.hidden = false;
            particulas = [];
            var reducido = reducirMovimiento();
            fin = performance.now() + (reducido ? 0 : duracionMs || 6000);
            rafaga(reducido ? 30 : 120);
            cuadro = window.requestAnimationFrame(dibujar);
        }

        function parar() {
            window.cancelAnimationFrame(cuadro);
            window.removeEventListener("resize", ajustar);
            particulas = [];
            if (lienzo && ctx) {
                ctx.clearRect(0, 0, ancho, alto);
                lienzo.hidden = true;
            }
        }

        return { lanzar: lanzar, parar: parar };
    })();

    window.Loteria = {
        FIGURAS: FIGURAS,
        ESTADOS: ESTADOS,
        urlCarta: urlCarta,
        pollear: pollear,
        filtroDeEstados: filtroDeEstados,
        confeti: confeti,
        reducirMovimiento: reducirMovimiento,
    };
})();