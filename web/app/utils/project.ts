import { COMMIT_TYPE_LABELS } from './lexicon.ts'
import { toTimestamp } from './schedule.ts'

export const PROJECT_REPOSITORY = 'tianyin231/AniSignal'
export const PROJECT_GITHUB_URL = `https://github.com/${PROJECT_REPOSITORY}`
export const PLUGIN_REPOSITORY = 'tianyin231/AstrBot_Plugin_AniSignal'
export const MAIBOT_PLUGIN_REPOSITORY = 'tianyin231/MaiBot_Plugin_AniSignal'
export const DSH_PLUGIN_REPOSITORY = 'tianyin231/DSH_Plugin_AniSignal'

export type ProjectRepositoryKey = 'anisignal' | 'plugin' | 'maibot' | 'dsh'

export interface ProjectRepositoryMeta {
  key: ProjectRepositoryKey
  full_name: string
  role: string
  short: string
  primary: boolean
  summary: string
}

/** GitHub 暂时读不到时，页面仍按这份清单展示主仓库与三款配套插件入口。 */
export const PROJECT_REPOSITORIES: ProjectRepositoryMeta[] = [
  { key: 'anisignal', full_name: PROJECT_REPOSITORY, role: '主站与服务端', short: '主站', primary: true, summary: '网站、采集引擎、事件追溯、活动日历与多通道推送服务，以及全部插件源码。' },
  { key: 'plugin', full_name: PLUGIN_REPOSITORY, role: 'AstrBot 插件', short: 'AstrBot', primary: false, summary: '面向 AstrBot 的 QQ 机器人插件，支持早报卡片与按会话订阅。' },
  { key: 'maibot', full_name: MAIBOT_PLUGIN_REPOSITORY, role: 'MaiBot 插件', short: 'MaiBot', primary: false, summary: '面向 MaiBot 的 QQ 机器人插件，内置 WebUI 配置与图文情报推送。' },
  { key: 'dsh', full_name: DSH_PLUGIN_REPOSITORY, role: 'DSH 插件', short: 'DSH', primary: false, summary: '面向 DeepSeek Harness 的插件，支持群聊与私聊查询和定时提醒。' },
]

export interface ProjectAuthor {
  name: string
  url: string | null
  avatar_url: string | null
}

export interface ProjectCommit {
  sha: string
  url: string
  title: string
  body: string | null
  committed_at: string
  author: ProjectAuthor
}

export interface ProjectRepository {
  key: ProjectRepositoryKey
  role: string
  name: string
  full_name: string
  url: string
  description: string | null
  default_branch: string | null
  stars: number | null
  forks: number | null
  /** 插件仓库读自清单文件（metadata.yaml / _manifest.json / package.json）；主仓库为 null，版本看 release。 */
  version: string | null
  release: { name: string; tag: string; url: string; published_at: string; body: string | null } | null
  commits: ProjectCommit[]
}

export interface ProjectOverview {
  repositories: ProjectRepository[]
  contributors: Array<ProjectAuthor & { contributions: number }>
  contributors_has_more: boolean
  fetched_at: string | null
  stale: boolean
}

/**
 * 汇总更新流：查看全部时以主仓库为主体、每个插件最多混排最新 2 条（防三款插件同步发版刷屏）；
 * 切换到单个仓库时完整展示该仓库的最近提交。
 */
export function selectProjectCommits<R extends { key: ProjectRepositoryKey; primary?: boolean; commits: ProjectCommit[] }>(
  repositories: R[],
  filter: 'all' | ProjectRepositoryKey,
  limit = 15,
  maxPerPluginInAll = 2,
): Array<ProjectCommit & { repo: R }> {
  const target = filter === 'all' ? repositories : repositories.filter(repo => repo.key === filter)
  return target
    .flatMap((repo) => {
      const sorted = [...repo.commits].sort((a, b) => toTimestamp(b.committed_at) - toTimestamp(a.committed_at))
      const capped = filter === 'all' && !repo.primary && repo.key !== 'anisignal' ? sorted.slice(0, maxPerPluginInAll) : sorted
      return capped.map(commit => ({ ...commit, repo }))
    })
    .sort((a, b) => toTimestamp(b.committed_at) - toTimestamp(a.committed_at))
    .slice(0, limit)
}

/** 把「fix(web): 标题」拆成读者看得懂的类型与标题；不符合约定写法的原样返回。 */
export function parseCommitTitle(title: string): { type: string, label: string, text: string } {
  const match = title.match(/^([a-z]+)(?:\([^)]*\))?!?[:：]\s*(\S.*)$/)
  if (!match) return { type: 'other', label: '更新', text: title }
  return { type: match[1]!, label: COMMIT_TYPE_LABELS[match[1]!] ?? '维护', text: match[2]! }
}

/** 发布说明是 Markdown：去掉标记，按纯文本展示。 */
export function plainNotes(markdown: string): string {
  return markdown
    .replace(/\r/g, '')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*([^*\n]+)\*\*/g, '$1')
    .replace(/`([^`\n]+)`/g, '$1')
    .replace(/\[([^\]\n]+)\]\([^)\s]+\)/g, '$1')
    .replace(/^(\s*)[-*]\s+/gm, '$1· ')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}
