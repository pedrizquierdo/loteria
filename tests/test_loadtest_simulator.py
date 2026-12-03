"""Pruebas focalizadas para el simulador de carga (sin red externa)."""

from tools.loadtest.simulator import check_winning_row, percentile, summarize_latencies


def test_check_winning_row_detecta_fila_completa():
    board = [{"id": i + 1, "position": i} for i in range(16)]
    # Fila 2 (posiciones 4, 5, 6, 7 -> cartas 5, 6, 7, 8)
    called = {5, 6, 7}
    assert check_winning_row(board, called) is None

    called.add(8)
    assert check_winning_row(board, called) == [5, 6, 7, 8]


def test_check_winning_row_rechaza_tablero_incompleto():
    assert check_winning_row([{"id": 1, "position": 0}], {1}) is None


def test_summarize_latencies_y_percentiles():
    vals = [10.0, 20.0, 30.0, 40.0, 100.0]
    summary = summarize_latencies(vals)
    assert summary["mean_ms"] == 40.0
    assert summary["p50_ms"] == 30.0
    assert summary["max_ms"] == 100.0
    assert percentile(vals, 95) > 80.0
    assert summarize_latencies([])["max_ms"] == 0.0
