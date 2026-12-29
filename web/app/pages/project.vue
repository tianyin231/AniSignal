<script setup lang="ts">
import { ArrowUpRight, Bot, ChevronDown, GitBranch, GitFork, MessageSquare, Star } from 'lucide-vue-next'
import { fmtTime } from '~/utils/admin-types'
import { relativeTime, toTimestamp } from '~/utils/schedule'
import { parseCommitTitle, plainNotes, PROJECT_GITHUB_URL, PROJECT_REPOSITORIES, type ProjectOverview, type ProjectRepository, type ProjectRepositoryKey } from '~/utils/project'

useSeoMeta({ title: '开源与更新 · AniSignal', description: '查看 AniSignal 主仓库与 AstrBot 插件仓库的最近更新和贡献者。' })

const { api } = usePublicApi()
const { data, status, error } = await useLazyAsyncData('project-github',
  (_app, { signal }) => api<ProjectOverview>('/api/project/github', { signal }),
)
const now = useState('project-reference-time', () => Date.now())

// 主仓库沿用品牌蓝，插件仓库用 AI 青，时间线里一眼分清来自哪个仓库。
const TONES: Record<ProjectRepositoryKey, { dot: string; soft: string }> = {
  anisignal: { dot: 'bg-brand', soft: 'bg-brand-soft text-brand-ink' },
  plugin: { dot: 'bg-ai', soft: 'bg-ai-soft text-ai-ink' },
}
const typeTone = (type: string) => (type === 'feat' ? 'bg-brand-soft text-brand-ink' : type === 'release' ? 'bg-ok/10 text-ok' : 'bg-chip text-ink-2')

type RepositoryView = ProjectRepository & { short: string; summary: string }
const repositories = computed<RepositoryView[]>(() => PROJECT_REPOSITORIES.map(base => ({
  name: base.full_name.split('/')[1] ?? base.full_name, url: `https://github.com/${base.full_name}`, description: null,
  default_branch: null, stars: null, forks: null, version: null, release: null, commits: [],
  ...base, ...data.value?.repositories?.find(repo => repo.key === base.key),
})))
const mainRepository = computed(() => repositories.value[0]!)
const contributors = computed(() => data.value?.contributors ?? [])

const filter = ref<'all' | ProjectRepositoryKey>('all')
const filters = computed(() => [{ key: 'all' as const, label: '全部' },
  ...repositories.value.map(repo => ({ key: repo.key, label: repo.short }))])
const shownRepositories = computed(() => repositories.value.filter(repo => filter.value === 'all' || repo.key === filter.value))
const timeline = computed(() => shownRepositories.value
  .flatMap(repo => repo.commits.map(commit => ({ ...commit, ...parseCommitTitle(commit.title), repo, at: fmtTime(commit.committed_at) })))
  .sort((a, b) => toTimestamp(b.committed_at) - toTimestamp(a.committed_at))
  .slice(0, 15))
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

    <!-- 两个仓库：整块可点，直达 GitHub -->
    <section class="panel grid divide-line-soft overflow-hidden max-md:divide-y md:grid-cols-2 md:divide-x" aria-label="开源仓库">
      <a
        v-for="repo in repositories"
        :key="repo.key"
        :href="repo.url"
        target="_blank"
        rel="noopener noreferrer"
        class="group flex min-w-0 items-start gap-3.5 p-4 transition-colors hover:bg-chip/50 sm:p-5"
      >
        <span class="grid size-11 shrink-0 place-items-center rounded-xl" :class="TONES[repo.key].soft" aria-hidden="true">
          <GitHubMark v-if="repo.key === 'anisignal'" :size="21" />
          <Bot v-else :size="21" />
        </span>
        <span class="min-w-0 flex-1">
          <span class="flex items-center gap-2">
            <strong class="truncate text-[17px] font-bold text-ink transition-colors group-hover:text-brand-ink">{{ repo.role }}</strong>
            <span v-if="versionOf(repo)" class="chip num shrink-0 bg-chip text-ink-2">{{ versionOf(repo) }}</span>
          </span>
          <span class="mt-1 line-clamp-2 text-[13px] leading-relaxed text-muted">{{ repo.description || repo.summary }}</span>
          <span class="mt-2 flex items-center gap-4 text-[13px] text-muted">
            <span class="inline-flex items-center gap-1"><Star :size="14" aria-hidden="true" /><span class="sr-only">Star </span><span class="num">{{ count(repo.stars) }}</span></span>
            <span class="inline-flex items-center gap-1"><GitFork :size="14" aria-hidden="true" /><span class="sr-only">Fork </span><span class="num">{{ count(repo.forks) }}</span></span>
            <time v-if="repo.commits[0]" :datetime="repo.commits[0].committed_at">{{ ago(repo.commits[0].committed_at) }}更新</time>
          </span>
        </span>
        <ArrowUpRight :size="17" class="mt-1 shrink-0 text-faint transition-colors group-hover:text-brand-ink" aria-hidden="true" />
      </a>
    </section>

    <p v-if="error || data?.stale" role="status" class="panel mt-4 border-warn/35 bg-warn/10 px-4 py-3 text-sm text-ink-2">
      GitHub 的部分数据暂时无法同步<span v-if="data?.fetched_at">，正在显示上次读取的记录</span>。也可以<a :href="PROJECT_GITHUB_URL" target="_blank" rel="noopener noreferrer" class="link">直接访问仓库</a>。
    </p>

    <div class="sd-detail mt-4 md:mt-6">
      <section class="panel overflow-hidden" aria-labelledby="updates-title" :aria-busy="status === 'pending'">
        <header class="flex items-center justify-between gap-3 border-b border-line px-4 py-2.5 sm:px-6 sm:py-3.5">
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
              <li v-for="commit in group.commits" :key="commit.sha">
                <component
                  :is="commit.body ? 'button' : 'a'"
                  v-bind="commit.body ? { type: 'button', 'aria-expanded': opened.includes(commit.sha) } : { href: commit.url, target: '_blank', rel: 'noopener noreferrer' }"
                  class="group flex w-full items-center gap-3 px-4 py-2.5 text-left transition-colors hover:bg-chip/50 sm:px-6 sm:py-3"
                  :title="commit.title"
                  @click="commit.body && toggle(commit.sha)"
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
                  <ChevronDown v-if="commit.body" :size="17" class="shrink-0 text-faint transition-transform duration-300" :class="{ 'rotate-180': opened.includes(commit.sha) }" aria-hidden="true" />
                  <ArrowUpRight v-else :size="17" class="shrink-0 text-faint" aria-hidden="true" />
                </component>
                <SmoothCollapse v-if="commit.body" :open="opened.includes(commit.sha)">
                  <div class="px-4 pb-4 pt-1 sm:px-6">
                    <pre class="whitespace-pre-wrap rounded-xl bg-chip/60 p-4 font-sans text-[14px] leading-relaxed text-ink-2 [overflow-wrap:anywhere]">{{ commit.body }}</pre>
                    <p class="mt-2 flex flex-wrap items-center gap-x-4 text-[13px] text-muted">
                      <span class="inline-flex items-center gap-1.5">
                        <img v-if="commit.author.avatar_url && !failedAvatars.includes(commit.author.avatar_url)" :src="commit.author.avatar_url" alt="" class="size-5 rounded-full" loading="lazy" decoding="async" referrerpolicy="no-referrer" @error="avatarFailed(commit.author.avatar_url)">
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
        <footer class="flex border-t border-line divide-x divide-line-soft">
          <a v-for="repo in shownRepositories" :key="repo.key" :href="commitsUrl(repo)" target="_blank" rel="noopener noreferrer" class="flex min-h-12 flex-1 items-center justify-center gap-1.5 px-3 text-[13px] text-muted transition-colors hover:bg-chip/50 hover:text-ink">
            {{ repo.short }}全部记录<ArrowUpRight :size="14" class="shrink-0" aria-hidden="true" />
          </a>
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
                  <img v-if="person.avatar_url && !failedAvatars.includes(person.avatar_url)" :src="person.avatar_url" alt="" class="absolute inset-0 size-full object-cover" loading="lazy" decoding="async" referrerpolicy="no-referrer" @error="avatarFailed(person.avatar_url)">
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
