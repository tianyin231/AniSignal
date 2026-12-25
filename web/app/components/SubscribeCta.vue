<template>
  <section class="panel-bleed flex items-center justify-between gap-3 px-4 py-3.5 md:p-5">
    <div class="min-w-0">
      <h2 class="text-base font-bold text-ink">邮件早报</h2>
      <p class="mono mt-1 truncate text-xs text-muted">每日 08:00 按关注推送</p>
    </div>
    <NuxtLink to="/account?tab=notify" class="inline-flex h-10 shrink-0 items-center rounded-[10px] bg-brand-soft px-4 text-sm font-semibold text-brand-ink transition-colors hover:bg-brand/20">
      设置通知
    </NuxtLink>
  </section>
</template>
