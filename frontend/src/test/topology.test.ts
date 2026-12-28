import { describe, expect, it } from 'vitest'
import { connected, layout } from '../lib/topology'

describe('service graph', () => {
  it('traverses dependencies and cycles once', () => {
    const result = connected('payment', [
      { source: 'order', target: 'payment' },
      { source: 'payment', target: 'user' },
      { source: 'user', target: 'order' },
      { source: 'catalog', target: 'inventory' },
    ])
    expect([...result].sort()).toEqual(['order', 'payment', 'user'])
  })
  it('places every registered service in the graph', () => {
    const positions = layout(['a', 'b', 'c', 'd'])
    expect(Object.keys(positions)).toHaveLength(4)
    expect(positions.a).not.toEqual(positions.b)
  })
})
