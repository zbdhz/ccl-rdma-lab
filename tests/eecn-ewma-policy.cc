#include "eecn-ewma-policy.h"

#include <array>
#include <cassert>

using ns3::EecnEwmaPolicy;

static unsigned Observe(EecnEwmaPolicy& policy, uint64_t time, uint16_t path,
                        bool marked, unsigned samples = 10)
{
  unsigned updates = 0;
  for (unsigned i = 0; i < samples; ++i)
    updates += policy.Observe(time, path, 2, marked);
  return updates;
}

static void CountRound(EecnEwmaPolicy& policy, std::array<unsigned, 2>& counts, unsigned packets)
{
  for (unsigned i = 0; i < packets; ++i)
  {
    const auto path = policy.SelectPath(1);
    assert(path == 1 || path == 2);
    ++counts[path - 1];
  }
}

int main()
{
  EecnEwmaPolicy broad, sparse, stale;
  assert(!Observe(broad, 0, 0, true));
  assert(!Observe(broad, 1, 1, true));
  assert(!Observe(broad, 2, 0, true));
  assert(broad.SelectPath(0) == 0);
  assert(!Observe(sparse, 0, 1, false, 2));
  assert(!Observe(sparse, 1, 0, true));
  assert(sparse.SelectPath(0) == 0);
  assert(!Observe(stale, 0, 1, false, 128));
  assert(!Observe(stale, 512001, 0, true));
  assert(stale.SelectPath(0) == 0);

  EecnEwmaPolicy localized;
  assert(localized.SelectPath(1) == 0);
  assert(!Observe(localized, 1, 1, false));
  assert(Observe(localized, 2, 0, true) == 1);
  std::array<unsigned, 2> counts{};
  CountRound(localized, counts, 1);
  assert(!Observe(localized, 64001, 0, true));
  assert(!Observe(localized, 64002, 1, false));
  assert(Observe(localized, 64003, 0, true) == 1);
  CountRound(localized, counts, 13);
  assert(counts[0] == 6 && counts[1] == 8);
  counts = {};
  CountRound(localized, counts, 12);
  assert(counts[0] == 4 && counts[1] == 8);

  assert(Observe(localized, 576004, 0, false, 20) == 1);
  counts = {};
  CountRound(localized, counts, 13);
  assert(counts[0] == 5 && counts[1] == 8);
  assert(Observe(localized, 640004, 0, false) == 1);
  assert(Observe(localized, 704004, 0, false) == 1);
  assert(Observe(localized, 768004, 0, false) == 1);
  assert(localized.SelectPath(1) == 0);
}
