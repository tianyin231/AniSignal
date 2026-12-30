<script setup lang="ts">
import { ArrowUpRight, Bot, ChevronDown, GitBranch, GitFork, MessageSquare, Star } from 'lucide-vue-next'
import { fmtTime } from '~/utils/admin-types'
import { relativeTime, toTimestamp } from '~/utils/schedule'
import {
  parseCommitTitle,
  plainNotes,
  PROJECT_GITHUB_URL,
  PROJECT_REPOSITORIES,
  selectProjectCommits,
  type ProjectOverview,
  type ProjectRepository,
  type ProjectRepositoryKey,
  type ProjectRepositoryMeta,
} from '~/utils/project'

useSeoMeta({ title: '开源与更新 · AniSignal', description: '查看 AniSignal 主仓库及 AstrBot / MaiBot / DSH 插件仓库的最近更新和贡献者。' })

const { api } = usePublicApi()
const { data, status, error } = await useLazyAsyncData('project-github',
  (_app, { signal }) => api<ProjectOverview>('/api/project/github', { signal }),
)
const now = useState('project-reference-time', () => Date.now())

// 主仓库沿用品牌蓝，三款机器人插件各自独立语义色，时间线里一眼分清归属。
const TONES: Record<ProjectRepositoryKey, { dot: string; soft: string }> = {
  anisignal: { dot: 'bg-brand', soft: 'bg-brand-soft text-brand-ink' },
  plugin: { dot: 'bg-ai', soft: 'bg-ai-soft text-ai-ink' },
  maibot: { dot: 'bg-hsr', soft: 'bg-hsr-soft text-hsr-ink' },
  dsh: { dot: 'bg-arknights', soft: 'bg-arknights-soft text-arknights-ink' },
}
const typeTone = (type: string) => (type === 'feat' ? 'bg-brand-soft text-brand-ink' : type === 'release' ? 'bg-ok/10 text-ok' : 'bg-chip text-ink-2')

type RepositoryView = ProjectRepository & ProjectRepositoryMeta
const repositories = computed<RepositoryView[]>(() => PROJECT_REPOSITORIES.map(base => ({
  name: base.full_name.split('/')[1] ?? base.full_name, url: `https://github.com/${base.full_name}`, description: null,
  default_branch: null, stars: null, forks: null, version: null, release: null, commits: [],
  ...base, ...data.value?.repositories?.find(repo => repo.key === base.key),
})))
const mainRepository = computed(() => repositories.value[0]!)
const pluginRepositories = computed(() => repositories.value.filter(repo => !repo.primary))
const contributors = computed(() => data.value?.contributors ?? [])

const filter = ref<'all' | ProjectRepositoryKey>('all')
const filters = computed(() => [{ key: 'all' as const, label: '全部' },
  ...repositories.value.map(repo => ({ key: repo.key, label: repo.short }))])
const activeRepository = computed(() => repositories.value.find(repo => repo.key === filter.value) ?? null)
const timeline = computed(() => selectProjectCommits(repositories.value, filter.value, 15, 2)
  .map(commit => ({ ...commit, ...parseCommitTitle(commit.title), at: fmtTime(commit.committed_at) })))
// 同一天的更新归到一起，日期只写一次
const days = computed(() => {
  const groups = new Map<string, typeof timeline.value>()
  for (const commit of timeline.value) {
    const day = commit.at.slice(0, 10)
    groups.set(day, [...(groups.get(day) ?? []), commit])
  }
  return [...groups].map(([day, commits]) => ({ day, commits }))
})
const opened = ref<string[]>([])
const toggle = (sha: string) => { opened.value = opened.value.includes(sha) ? opened.value.filter(item => item !== sha) : [...opened.value, sha] }
const notesOpen = ref(false)

const versionOf = (repo: RepositoryView) => repo.version ?? repo.release?.tag ?? null
const commitsUrl = (repo: RepositoryView) => `${repo.url}/commits/${encodeURIComponent(repo.default_branch ?? 'main')}`
const ago = (value: string) => relativeTime(toTimestamp(value), now.value)
const count = (value?: number | null) => value == null ? '—' : value.toLocaleString('zh-CN')
const failedAvatars = ref<string[]>([])
const avatarFailed = (url: string) => { if (!failedAvatars.value.includes(url)) failedAvatars.value.push(url) }
</script>

<template>
  <div>
    <PageHead title="开源与更新" />

    <!-- 一主三从：主仓库通栏置顶，三款配套机器人插件在下方生态带三列铺开 -->
    <section class="panel overflow-hidden" aria-label="开源仓库">
      <a
        :href="mainRepository.url"
        target="_blank"
        rel="noopener noreferrer"
        class="group flex min-w-0 items-start gap-4 p-5 transition-colors hover:bg-chip/45 sm:items-center sm:p-6"
      >
        <span class="grid size-12 shrink-0 place-items-center rounded-2xl sm:size-14" :class="TONES.anisignal.soft" aria-hidden="true">
          <GitHubMark :size="26" />
        </span>
        <span class="min-w-0 flex-1">
          <span class="flex flex-wrap items-center gap-2">
            <strong class="text-[19px] font-bold leading-snug text-ink transition-colors group-hover:text-brand-ink sm:text-[21px]">{{ mainRepository.role }}</strong>
            <span class="chip shrink-0 bg-brand-soft font-semibold text-brand-ink">主仓库</span>
            <span v-if="versionOf(mainRepository)" class="chip num shrink-0 bg-chip text-ink-2">{{ versionOf(mainRepository) }}</span>
          </span>
          <span class="mt-1.5 block max-w-3xl text-[14px] leading-relaxed text-muted">{{ mainRepository.description || mainRepository.summary }}</span>
          <span class="mt-2.5 flex flex-wrap items-center gap-x-5 gap-y-1 text-[13px] text-muted">
            <span class="mono text-faint">{{ mainRepository.full_name }}</span>
            <span class="inline-flex items-center gap-1"><Star :size="14" aria-hidden="true" /><span class="sr-only">Star </span><span class="num font-semibold text-ink-2">{{ count(mainRepository.stars) }}</span></span>
            <span class="inline-flex items-center gap-1"><GitFork :size="14" aria-hidden="true" /><span class="sr-only">Fork </span><span class="num font-semibold text-ink-2">{{ count(mainRepository.forks) }}</span></span>
            <time v-if="mainRepository.commits[0]" :datetime="mainRepository.commits[0].committed_at">{{ ago(mainRepository.commits[0].committed_at) }}更新</time>
          </span>
        </span>
        <span class="hidden shrink-0 items-center gap-1 rounded-xl border border-line bg-card px-3.5 py-2 text-[13px] font-semibold text-ink-2 transition-colors group-hover:border-brand/40 group-hover:text-brand-ink sm:inline-flex">
          访问仓库<ArrowUpRight :size="15" aria-hidden="true" />
        </span>
        <ArrowUpRight :size="18" class="mt-1 shrink-0 text-faint sm:hidden" aria-hidden="true" />
      </a>

      <div class="border-t border-line-soft bg-canvas/35 dark:bg-white/[0.02]">
        <p class="px-5 pt-3 text-xs font-semibold text-muted sm:px-6">配套机器人插件</p>
        <div class="grid divide-line-soft max-md:divide-y md:grid-cols-3 md:divide-x">
          <a
            v-for="repo in pluginRepositories"
            :key="repo.key"
            :href="repo.url"
            target="_blank"
            rel="noopener noreferrer"
            class="group flex min-w-0 items-start gap-3 px-5 py-3.5 transition-colors hover:bg-chip/50 sm:px-6"
          >
            <span class="mt-0.5 grid size-8 shrink-0 place-items-center rounded-xl" :class="TONES[repo.key].soft" aria-hidden="true">
              <Bot :size="16" />
            </span>
            <span class="min-w-0 flex-1">
              <span class="flex items-center gap-1.5">
                <strong class="truncate text-[15px] font-semibold text-ink transition-colors group-hover:text-brand-ink">{{ repo.role }}</strong>
                <span v-if="versionOf(repo)" class="chip num shrink-0 bg-chip text-ink-2">{{ versionOf(repo) }}</span>
              </span>
              <span class="mt-1 line-clamp-2 text-[12.5px] leading-relaxed text-muted">{{ repo.summary }}</span>
              <span class="mt-2 flex items-center gap-3 text-[12px] text-faint">
                <span class="inline-flex items-center gap-1"><Star :size="12" aria-hidden="true" /><span class="sr-only">Star </span><span class="num">{{ count(repo.stars) }}</span></span>
                <time v-if="repo.commits[0]" :datetime="repo.commits[0].committed_at">{{ ago(repo.commits[0].committed_at) }}更新</time>
              </span>
            </span>
            <ArrowUpRight :size="15" class="mt-1 shrink-0 text-faint transition-colors group-hover:text-brand-ink" aria-hidden="true" />
          </a>
        </div>
      </div>
    </section>

    <p v-if="error || data?.stale" role="status" class="panel mt-4 border-warn/35 bg-warn/10 px-4 py-3 text-sm text-ink-2">
      GitHub 的部分数据暂时无法同步<span v-if="data?.fetched_at">，正在显示上次读取的记录</span>。也可以<a :href="PROJECT_GITHUB_URL" target="_blank" rel="noopener noreferrer" class="link">直接访问仓库</a>。
    </p>

    <div class="sd-detail mt-4 md:mt-6">
      <section class="panel overflow-hidden" aria-labelledby="updates-title" :aria-busy="status === 'pending'">
        <header class="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-2.5 sm:px-6 sm:py-3.5">
          <h2 id="updates-title" class="text-[17px] font-bold text-ink">最近更新</h2>
          <SegTabs v-model="filter" :options="filters" label="按仓库筛选" />
        </header>

        <div v-if="status === 'pending' && !data" role="status" class="space-y-5 px-4 py-6 sm:px-6">
          <span class="sr-only">正在加载 GitHub 更新记录…</span>
          <div v-for="i in 6" :key="i" class="space-y-2.5" aria-hidden="true"><div class="sd-skeleton h-4 w-3/4 rounded" /><div class="sd-skeleton h-3 w-1/3 rounded" /></div>
        </div>
        <div v-else-if="days.length" :key="filter" class="sd-reveal">
          <section v-for="group in days" :key="group.day" class="border-b border-line-soft pb-1.5 last:border-0">
            <h3 class="flex items-baseline gap-2 px-4 pb-1 pt-4 text-[13px] sm:px-6">
              <span class="num font-semibold text-ink">{{ group.day }}</span>
              <span class="text-muted">{{ ago(group.commits[0]!.committed_at) }}</span>
            </h3>
            <ol>
              <li v-for="commit in group.commits" :key="`${commit.repo.key}-${commit.sha}`">
                <component
                  :is="commit.body ? 'button' : 'a'"
                  v-bind="commit.body ? { type: 'button', 'aria-expanded': opened.includes(`${commit.repo.key}-${commit.sha}`) } : { href: commit.url, target: '_blank', rel: 'noopener noreferrer' }"
                  class="group flex w-full items-center gap-3 px-4 py-2.5 text-left transition-colors hover:bg-chip/50 sm:px-6 sm:py-3"
                  :title="commit.title"
                  @click="commit.body && toggle(`${commit.repo.key}-${commit.sha}`)"
                >
                  <!-- 手机两行：标题在上，类型与来源在下；平板以上并成一行 -->
                  <span class="min-w-0 flex-1 sm:flex sm:items-center sm:gap-3">
                    <span class="block text-pretty text-[15px] font-semibold leading-snug text-ink transition-colors [overflow-wrap:anywhere] group-hover:text-brand-ink sm:order-2 sm:min-w-0 sm:flex-1">{{ commit.text }}</span>
                    <span class="mt-1.5 flex items-center gap-2 text-[13px] text-muted sm:contents">
                      <span class="chip shrink-0 font-semibold sm:order-1" :class="typeTone(commit.type)">{{ commit.label }}</span>
                      <span class="inline-flex shrink-0 items-center gap-1.5 sm:order-3"><span class="size-1.5 rounded-full" :class="TONES[commit.repo.key].dot" aria-hidden="true" />{{ commit.repo.short }}</span>
                      <time class="num shrink-0 tabular-nums sm:order-4" :datetime="commit.committed_at">{{ commit.at.slice(11) }}</time>
                    </span>
                  </span>
                  <ChevronDown v-if="commit.body" :size="17" class="shrink-0 text-faint transition-transform duration-300" :class="{ 'rotate-180': opened.includes(`${commit.repo.key}-${commit.sha}`) }" aria-hidden="true" />
                  <ArrowUpRight v-else :size="17" class="shrink-0 text-faint" aria-hidden="true" />
                </component>
                <SmoothCollapse v-if="commit.body" :open="opened.includes(`${commit.repo.key}-${commit.sha}`)">
                  <div class="px-4 pb-4 pt-1 sm:px-6">
                    <pre class="whitespace-pre-wrap rounded-xl bg-chip/60 p-4 font-sans text-[14px] leading-relaxed text-ink-2 [overflow-wrap:anywhere]">{{ commit.body }}</pre>
                    <p class="mt-2 flex flex-wrap items-center gap-x-4 text-[13px] text-muted">
                      <span class="inline-flex items-center gap-1.5">
                        <img v-if="commit.author.avatar_url && !failedAvatars.includes(commit.author.avatar_url)" referrerpolicy="no-referrer" loading="lazy" decoding="async" :src="commit.author.avatar_url" alt="" class="size-5 rounded-full" @error="avatarFailed(commit.author.avatar_url)">
                        {{ commit.author.name }}
                      </span>
                      <a :href="commit.url" target="_blank" rel="noopener noreferrer" class="link inline-flex min-h-10 items-center gap-1">在 GitHub 查看 {{ commit.sha.slice(0, 7) }}<ArrowUpRight :size="14" aria-hidden="true" /></a>
                    </p>
                  </div>
                </SmoothCollapse>
              </li>
            </ol>
          </section>
        </div>
        <p v-else class="px-5 py-12 text-center text-sm text-muted">暂时没有可展示的提交记录。</p>
        <footer class="border-t border-line">
          <a
            v-if="activeRepository"
            :href="commitsUrl(activeRepository)"
            target="_blank"
            rel="noopener noreferrer"
            class="flex min-h-12 items-center justify-center gap-1.5 px-4 text-[13px] font-medium text-ink-2 transition-colors hover:bg-chip/50 hover:text-brand-ink"
          >
            查看 {{ activeRepository.role }} 全部记录<ArrowUpRight :size="14" class="shrink-0" aria-hidden="true" />
          </a>
          <div v-else class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-2.5 text-[13px] sm:px-6">
            <a :href="commitsUrl(mainRepository)" target="_blank" rel="noopener noreferrer" class="inline-flex min-h-9 items-center gap-1.5 font-semibold text-ink-2 transition-colors hover:text-brand-ink">
              主仓库全部提交<ArrowUpRight :size="14" class="shrink-0" aria-hidden="true" />
            </a>
            <div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-muted">
              <a
                v-for="repo in pluginRepositories"
                :key="repo.key"
                :href="commitsUrl(repo)"
                target="_blank"
                rel="noopener noreferrer"
                class="inline-flex min-h-9 items-center gap-1 transition-colors hover:text-ink"
              >
                <span class="size-1.5 rounded-full" :class="TONES[repo.key].dot" aria-hidden="true" />{{ repo.short }}<ArrowUpRight :size="12" class="shrink-0 text-faint" aria-hidden="true" />
              </a>
            </div>
          </div>
        </footer>
      </section>

      <aside class="space-y-4 lg:sticky lg:top-[88px]">
        <section v-if="mainRepository.release" class="panel px-4 pb-2 pt-4 md:px-5" aria-labelledby="release-title">
          <p class="flex items-center justify-between gap-3 text-[13px] text-muted">
            <span>最新发布</span><time class="num tabular-nums" :datetime="mainRepository.release.published_at">{{ fmtTime(mainRepository.release.published_at).slice(0, 10) }}</time>
          </p>
          <h2 id="release-title" class="mt-1 text-[17px] font-bold leading-snug text-ink">
            <a :href="mainRepository.release.url" target="_blank" rel="noopener noreferrer" class="transition-colors [overflow-wrap:anywhere] hover:text-brand-ink">{{ mainRepository.release.name }}</a>
          </h2>
          <template v-if="mainRepository.release.body">
            <button type="button" class="link mt-1 inline-flex min-h-10 items-center gap-1 text-[13px]" :aria-expanded="notesOpen" @click="notesOpen = !notesOpen">
              {{ notesOpen ? '收起说明' : '发布说明' }}<ChevronDown :size="15" class="transition-transform duration-300" :class="{ 'rotate-180': notesOpen }" aria-hidden="true" />
            </button>
            <SmoothCollapse :open="notesOpen">
              <pre class="max-h-[60vh] overflow-y-auto whitespace-pre-wrap pb-3 font-sans text-[14px] leading-relaxed text-ink-2 [overflow-wrap:anywhere]">{{ plainNotes(mainRepository.release.body) }}</pre>
            </SmoothCollapse>
          </template>
        </section>

        <section class="panel px-4 pb-4 pt-4 md:px-5" aria-labelledby="contributors-title">
          <header class="flex items-center justify-between gap-3">
            <h2 id="contributors-title" class="text-[17px] font-bold text-ink">参与者</h2>
            <a :href="`${mainRepository.url}/graphs/contributors`" target="_blank" rel="noopener noreferrer" class="link text-[13px]">全部贡献</a>
          </header>
          <ul v-if="contributors.length" class="mt-2">
            <li v-for="person in contributors" :key="person.name" class="border-t border-line-soft">
              <a :href="person.url || undefined" target="_blank" rel="noopener noreferrer" class="group flex items-center gap-3 py-2.5">
                <span class="relative grid size-10 shrink-0 place-items-center overflow-hidden rounded-full bg-chip font-bold text-ink-2" aria-hidden="true">
                  {{ person.name.slice(0, 1).toUpperCase() }}
                  <img v-if="person.avatar_url && !failedAvatars.includes(person.avatar_url)" referrerpolicy="no-referrer" loading="lazy" decoding="async" :src="person.avatar_url" alt="" class="absolute inset-0 size-full object-cover" @error="avatarFailed(person.avatar_url)">
                </span>
                <span class="min-w-0 flex-1 truncate text-[15px] font-semibold text-ink transition-colors group-hover:text-brand-ink">{{ person.name }}</span>
                <span class="shrink-0 text-[13px] text-muted"><span class="num">{{ count(person.contributions) }}</span> 次提交</span>
              </a>
            </li>
          </ul>
          <UiSkeleton v-else-if="status === 'pending'" variant="lines" :rows="2" label="正在读取贡献记录…" class="py-4" />
          <p v-else class="py-4 text-sm text-muted">贡献记录暂时不可用。</p>
          <div class="mt-2 grid grid-cols-2 gap-2">
            <a :href="`${mainRepository.url}/issues`" target="_blank" rel="noopener noreferrer" class="sd-press inline-flex h-11 items-center justify-center gap-1.5 rounded-xl bg-brand-soft text-[13px] font-semibold text-brand-ink hover:bg-brand/20"><MessageSquare :size="15" aria-hidden="true" />反馈问题</a>
            <a :href="`${mainRepository.url}/pulls`" target="_blank" rel="noopener noreferrer" class="sd-press inline-flex h-11 items-center justify-center gap-1.5 rounded-xl bg-chip text-[13px] font-semibold text-ink-2 hover:text-ink"><GitBranch :size="15" aria-hidden="true" />参与贡献</a>
          </div>
        </section>
      </aside>
    </div>
  </div>
</template>
