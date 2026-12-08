"""Cambios de ratio de los CEDEARs, detectados con el precio del activo de origen.

El historial de BYMA (data912) no se ajusta cuando cambia el ratio de un CEDEAR o cuando la acción de origen
hace un split: el precio del CEDEAR salta de golpe (Netflix, 17-nov-2025: −90 %). El precio de Yahoo del activo
de origen sí viene ajustado por splits. Con los dos se calcula el ratio implícito de cada día:

    R = precio de origen (US$) × dólar del CEDEAR / precio del CEDEAR

R se mueve poco de un día a otro (brecha y prima). Un escalón que se mantiene es un cambio de ratio. El factor
k = R después / R antes: los precios anteriores a esa fecha se dividen por k para compararlos con los nuevos.
Las cantidades no se tocan: el cambio de ratio de la tenencia se carga como operación en la app.
"""
import statistics

W = 5          # ruedas a cada lado para comparar medianas
MIN_JUMP = 1.25  # escalón mínimo (25 %) para considerarlo cambio de ratio


def snap(k):
    """Redondea k a una fracción simple (3, 2, 1/3, 10, 5/3…): entero si está a menos de 5 %, medios o tercios
    a menos de 3 %, otras fracciones a menos de 1,5 %. Si nada encaja, 4 decimales. Tolerancias amplias porque
    el ratio implícito tiene el ruido de la brecha y de la prima del día."""
    if not k or k <= 0:
        return None
    inv = k < 1
    x = 1 / k if inv else k
    best = None
    for den in range(1, 11):
        tol = 0.05 if den == 1 else 0.03 if den <= 3 else 0.015
        num = round(x * den)
        if num < 1 or num > 1000:
            continue
        f = num / den
        err = abs(x / f - 1)
        if err < tol:
            best = f
            break
    v = best if best else x
    return round(1 / v if inv else v, 6)


def implied(ced, us, fxf):
    """Serie ordenada [(fecha, R)] en los días que tienen los tres datos. fxf(fecha) -> factor de moneda o None."""
    out = []
    for d in sorted(ced):
        p, u = ced.get(d), us.get(d)
        f = fxf(d)
        if p and u and f and p > 0 and u > 0:
            out.append((d, u * f / p))
    return out


def detect(series):
    """series: [(fecha, R)]. Devuelve [[fecha_desde, k], ...]: los precios con fecha < fecha_desde se dividen por k."""
    n = len(series)
    if n < 2 * W:
        return []
    found = []
    i = W
    while i <= n - W:
        r_prev, r_now = series[i - 1][1], series[i][1]
        step = r_now / r_prev
        if step > MIN_JUMP or step < 1 / MIN_JUMP:
            before = statistics.median(x[1] for x in series[max(0, i - W):i])
            after = statistics.median(x[1] for x in series[i:i + W])
            k = after / before
            # el escalón tiene que mantenerse (no es un dato malo de un día) y ir en el mismo sentido
            if (k > MIN_JUMP or k < 1 / MIN_JUMP) and (k > 1) == (step > 1):
                found.append([series[i][0], snap(k)])
                i += W
                continue
        i += 1
    return found


def factor_at(adj, d):
    """Factor acumulado para un precio de la fecha d (producto de los k de los cambios posteriores a d)."""
    f = 1.0
    for desde, k in adj:
        if d < desde:
            f *= k
    return f


def nearest_fx(fx, d, back=6):
    """Dólar de la fecha d o de hasta `back` días antes (fines de semana y feriados)."""
    import datetime
    x = datetime.date.fromisoformat(d)
    for _ in range(back + 1):
        v = fx.get(x.isoformat())
        if v:
            return v
        x -= datetime.timedelta(days=1)
    return None
