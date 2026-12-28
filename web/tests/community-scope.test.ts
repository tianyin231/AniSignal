import assert from 'node:assert/strict'
import test from 'node:test'
import { routeScope } from '../app/utils/community-scope.ts'

test('游戏栏目、顶栏和正文均不继承主题流或快讯', () => {
  for (const path of ['/official', '/products', '/events', '/steam', '/calendar', '/columns']) {
    assert.equal(routeScope(path, '', 'git', 'feed'), 'all')
    assert.equal(routeScope(path, '', 'ai', 'news'), 'all')
    assert.equal(routeScope(path, 'wuwa', 'wuwa', 'game'), 'wuwa')
  }
  assert.equal(routeScope('/events', '', 'wuwa', 'game'), 'wuwa')
  assert.equal(routeScope('/columns', 'git', 'git', 'feed'), 'git')
  assert.equal(routeScope('/search', 'all', 'git', 'feed'), 'all')
})
