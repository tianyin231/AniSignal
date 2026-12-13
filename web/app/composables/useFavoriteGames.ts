export function useFavoriteGames() {
  const { communities } = useGameSection()
  const { hidden } = useHiddenCommunities()
  const { favorites, setFavorites } = useCalendarState()
  const games = computed(() => communities.value.filter(c => c.domain === 'game' && !hidden.value.has(c.key)))
  const selected = computed(() => games.value.filter(c => favorites.value?.games.includes(c.key)).map(c => c.key))
  const selection = computed(() => favorites.value?.enabled ? selected.value.join(',') : '')
  return { games, selected, selection, setFavorites }
}
