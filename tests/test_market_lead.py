import copy
import unittest

from market_lead import select_market_lead

AS_OF = '2026-12-07T10:00:00-05:00'


def source(value, label):
    if not isinstance(value, str) or not value.strip() or value.startswith('http:'):
        raise ValueError(label)
    return value


def mover(name, change, sector=None, **extra):
    row = {'name': name, 'move_pct': change, 'source': 'Reuters'}
    if sector:
        row['sector'] = sector
    return {**row, **extra}


def snapshot(movers, sectors=None):
    result = {'as_of': AS_OF, 'benchmark': {'name': 'Nasdaq', 'move_pct': -1.5}, 'movers': movers}
    if sectors is not None:
        result['sectors'] = sectors
    return result


def select(data, **kwargs):
    return select_market_lead(data, as_of=kwargs.get('as_of', AS_OF), source='Reuters', validate_source=source)


class MarketLeadTests(unittest.TestCase):
    def test_breadth_beats_largest_stock_and_driver_beats_lower_sector_average(self):
        data = snapshot([
            mover('Tesla', -10.6, 'Automobiles'),
            mover('Micron', -8, 'Chips', catalyst={'summary': 'Bernstein downgraded it', 'source': 'Bloomberg'}),
            mover('Nvidia', -5, 'Chips', reported_index_driver=True,
                  catalyst={'summary': 'it delayed a filing', 'source': 'Reuters'}),
            mover('Broadcom', -2.6, 'Chips'),
            mover('Rail A', -9, 'Transportation'), mover('Rail B', -8, 'Transportation'),
            mover('Rail C', -7, 'Transportation'),
        ])
        result = select(data)
        self.assertEqual(result['selection']['label'], 'Chips')
        self.assertEqual([x['name'] for x in result['selection']['examples']], ['Nvidia', 'Micron'])
        self.assertIn('Bernstein downgraded it', result['summary'])
        self.assertNotIn('Tesla', result['summary'])
        self.assertLess(len(result['summary']), 400)
        self.assertEqual(result['selection']['examples'][1]['catalyst']['source'], 'Bloomberg')

    def test_two_peers_need_aligned_strong_proxy(self):
        data = snapshot([mover('A', -2, 'Chips'), mover('B', -3, 'Chips')])
        self.assertIsNone(select(data))
        data['sectors'] = [{'name': 'Chips', 'move_pct': -2, 'source': 'Reuters'}]
        self.assertEqual(select(data)['selection']['kind'], 'sector')
        data['sectors'][0]['move_pct'] = 2
        self.assertIsNone(select(data))

    def test_strict_majority_and_strength(self):
        data = snapshot([mover('A', -3, 'Chips'), mover('B', -3, 'Chips'),
                         mover('C', 1, 'Chips'), mover('D', 1, 'Chips')],
                        [{'name': 'Chips', 'move_pct': -2, 'source': 'Reuters'}])
        self.assertIsNone(select(data))
        data = snapshot([mover('A', -.3, 'Chips'), mover('B', -.4, 'Chips'), mover('C', -.5, 'Chips')])
        self.assertIsNone(select(data))

    def test_contribution_ranks_when_complete(self):
        data = snapshot([mover(n, -3, group, contribution_pp=c)
                         for group, names, c in [('Chips', ['A','B','C'], -.1),
                                                ('Banks', ['D','E','F'], -.3)] for n in names])
        self.assertEqual(select(data)['selection']['label'], 'Banks')

    def test_verified_contribution_selects_the_index_example(self):
        data = snapshot([mover('Reported', -5, 'Chips', reported_index_driver=True, contribution_pp=-0.1),
                         mover('Measured', -4, 'Chips', contribution_pp=-0.4),
                         mover('Third', -3, 'Chips', contribution_pp=-0.2)])
        self.assertEqual(select(data)['selection']['examples'][0]['name'], 'Measured')

    def test_standalone_requires_big_move_or_verified_driver_and_never_claims_drag(self):
        self.assertIsNone(select(snapshot([mover('A', -5)])))
        result = select(snapshot([mover('Tesla', -10.6)]))
        self.assertEqual(result['selection']['kind'], 'stock')
        self.assertIn('stood out', result['summary'])
        self.assertNotIn('drag', result['summary'])
        self.assertIsNotNone(select(snapshot([mover('A', -2, reported_index_driver=True)])))
        self.assertIsNone(select(snapshot([mover('A', 10)])))

    def test_equal_instants_and_no_input_mutation(self):
        data = snapshot([mover('Tesla', -10)])
        original = copy.deepcopy(data)
        self.assertIsNotNone(select(data, as_of='2026-12-07T15:00:00+00:00'))
        self.assertEqual(data, original)
        for timestamp in ['2026-12-07T10:01:00-05:00', '2026-12-07T10:00:00']:
            with self.assertRaises(ValueError):
                select(data, as_of=timestamp)

    def test_invalid_shapes_numbers_duplicates_and_sources_fail_closed(self):
        base = snapshot([mover('Tesla', -10)])
        variations = []
        for field, value in [('move_pct', True), ('move_pct', float('nan')),
                             ('move_pct', float('inf')), ('reported_index_driver', 'yes'),
                             ('source', 'http://bad'), ('contribution_pp', False),
                             ('extra', 1), ('catalyst', {'summary':'reason','source':'http://bad'})]:
            data = copy.deepcopy(base)
            data['movers'][0][field] = value
            variations.append(data)
        duplicate = copy.deepcopy(base)
        duplicate['movers'].append(mover('tesla', -11))
        variations.append(duplicate)
        for data in variations:
            with self.subTest(data=data), self.assertRaises(ValueError):
                select(data)


if __name__ == '__main__':
    unittest.main()
