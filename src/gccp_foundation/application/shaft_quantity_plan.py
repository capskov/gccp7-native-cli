"""Produce auditable natural-quantity expressions for rectangular shaft analogues."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def positive(value, label):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f'{label} must be numeric') from None
    if not number.is_finite() or number <= 0 or number > 10000000:
        raise ValueError(f'{label} must be finite and positive')
    return number


def fmt(n):
    return format(n.normalize(), 'f')


def geometry(d, count):
    l, w, h = (positive(d[k], k) for k in ('length_m', 'width_m', 'depth_m'))
    n = positive(count, 'count')
    if n != n.to_integral_value():
        raise ValueError('Shaft count must be a whole number')
    a, b, c, k = map(fmt, (l, w, h, n))
    return {
        'wall_area': (n * 2 * (l+w) * h, f'{k}*2*({a}+{b})*{c}', 'm2'),
        'plan_area': (n*l*w, f'{k}*{a}*{b}', 'm2'),
        'perimeter': (n*2*(l+w), f'{k}*2*({a}+{b})', 'm'),
        'box_volume': (n*l*w*h, f'{k}*{a}*{b}*{c}', 'm3'),
    }


def plan_shaft_quantities(request):
    source = request.get('reference_source')
    if not isinstance(source, str) or not source.strip():
        raise ValueError('A reviewed reference source is required')
    results = []
    seen = set()
    for shaft in request['shafts']:
        name = shaft['name']
        if not isinstance(name, str) or not name.strip() or name in seen:
            raise ValueError('Give each shaft group a distinct name')
        seen.add(name)
        ref = geometry(shaft['reference'], shaft['reference'].get('count', 1))
        live = geometry(shaft['target'], shaft['target']['count'])
        items = []
        for i in shaft['items']:
            driver = i['driver']
            if driver not in ref:
                raise ValueError(f'Unknown scaling driver: {driver}')
            q0 = positive(i['reference_quantity'], 'reference quantity')
            a0, a1 = ref[driver][0], live[driver][0]
            calculated = q0*a1/a0
            items.append(dict(name=i['name'], unit=i['unit'], driver=driver, reference_quantity=fmt(q0),
                              factor=fmt((a1/a0).quantize(Decimal('0.000001'),rounding=ROUND_HALF_UP)),
                              reference_driver=fmt(a0), target_driver=fmt(a1),
                              natural_quantity=fmt(calculated.quantize(Decimal('0.001'),rounding=ROUND_HALF_UP)),
                              expression=f'({fmt(q0)}/{fmt(a0)})*({live[driver][1]})'))
        results.append(dict(name=name, wall_area_m2=fmt(live['wall_area'][0]),
                            wall_area_expression=live['wall_area'][1],
                            drivers={k:dict(quantity=fmt(v[0]),expression=v[1],unit=v[2]) for k,v in live.items()},
                            items=items))
    if not results:
        raise ValueError('At least one shaft group is required')
    return dict(reference_source=source, shafts=results, business_dispatches=0, estimate_only=True)
