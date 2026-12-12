#include "eecn-window-policy.h"

#include <array>
#include <cassert>

using ns3::EecnWindowPolicy;

static void ObserveWindow(EecnWindowPolicy& policy, uint64_t start,
                          const std::array<int, 4>& marks, uint8_t mode) {
  for (uint16_t path = 0; path < marks.size(); ++path) {
    for (int sample = 0; sample < 10; ++sample)
      policy.Observe(start, path, marks.size(), sample < marks[path], mode);
  }
}

static unsigned CountPathOne(EecnWindowPolicy& policy) {
  unsigned count = 0;
  for (unsigned i = 0; i < 300; ++i)
    count += policy.SelectPath() == 1;
  return count;
}

int main() {
  EecnWindowPolicy spatial, rising, falling;
  ObserveWindow(spatial, 0, {0, 0, 0, 0}, 1);
  ObserveWindow(rising, 0, {0, 0, 0, 0}, 2);
  ObserveWindow(falling, 0, {7, 0, 0, 0}, 2);
  ObserveWindow(spatial, 16000, {4, 0, 0, 0}, 1);
  ObserveWindow(rising, 16000, {4, 0, 0, 0}, 2);
  ObserveWindow(falling, 16000, {4, 0, 0, 0}, 2);
  const auto spatialDecision = spatial.Observe(32000, 0, 4, false, 1);
  const auto risingDecision = rising.Observe(32000, 0, 4, false, 2);
  const auto fallingDecision = falling.Observe(32000, 0, 4, false, 2);
  assert(spatialDecision.weightsChanged && risingDecision.weightsChanged);
  assert(!fallingDecision.weightsChanged && !risingDecision.notifyCc);
  assert(CountPathOne(rising) < CountPathOne(spatial));

  EecnWindowPolicy sparse;
  for (uint64_t start : {uint64_t{0}, uint64_t{16000}}) {
    for (int sample = 0; sample < 10; ++sample)
      sparse.Observe(start, 0, 4, true, 2);
    const auto decision = sparse.Observe(start + 16000, 0, 4, false, 2);
    assert(!decision.notifyCc && !decision.weightsChanged);
  }

  EecnWindowPolicy broad;
  ObserveWindow(broad, 0, {3, 3, 3, 3}, 2);
  ObserveWindow(broad, 16000, {3, 3, 3, 3}, 2);
  const auto decision = broad.Observe(32000, 0, 4, true, 2);
  assert(!decision.notifyCc && !decision.weightsChanged);
}
