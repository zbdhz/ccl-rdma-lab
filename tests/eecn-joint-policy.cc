#include "eecn-joint-policy.h"

#include <array>
#include <cassert>

using ns3::EecnJointPolicy;

static EecnJointPolicy::Decision Sample(EecnJointPolicy& policy, uint64_t now,
                                        uint16_t path, bool marked)
{
  EecnJointPolicy::Decision result;
  for (int i = 0; i < 3; ++i)
    result = policy.Observe(now, path, 4, marked);
  return result;
}

int main()
{
  // A mark arriving after a migration may belong to a packet sent before it.
  for (auto mode : {EecnJointPolicy::Verify, EecnJointPolicy::Arrival, EecnJointPolicy::Hold})
  {
    EecnJointPolicy policy;
    for (unsigned p = 1; p < 4; ++p)
      Sample(policy, 0, p, false);
    for (int i = 0; i < 2; ++i)
      policy.Observe(0, 0, 4, true, mode);
    auto first = policy.Observe(0, 0, 4, true, mode);
    assert(first.started && first.newWeight == 4 && first.generation == 1 && policy.Generation() == 1);
    assert(!first.strongCut && first.Scale(mode, .25) == .25);
    auto stale = policy.Observe(100, 0, 4, true, mode, 1, 0);
    assert(stale.delayed && stale.accepted == (mode == EecnJointPolicy::Arrival));
    auto atBoundary = policy.Observe(64000, 0, 4, true, mode, 1, 0);
    assert(atBoundary.strongCut == (mode == EecnJointPolicy::Arrival));
    assert(atBoundary.enough == atBoundary.strongCut);
    if (mode != EecnJointPolicy::Arrival)
    {
      const auto fresh = policy.Observe(65000, 0, 4, true, mode, 1, 1);
      assert(fresh.postMarks == 1 && fresh.accepted && !fresh.strongCut);
      const auto check = policy.Observe(66000, 0, 4, true, mode, 1, 1);
      assert(check.enough && check.strongCut == (mode == EecnJointPolicy::Verify));
      assert(check.newWeight == (mode == EecnJointPolicy::Verify ? 1 : 4));
    }
  }
  for (unsigned end : {63999, 64000, 256000, 256001})
  {
    EecnJointPolicy policy;
    for (unsigned p = 1; p < 4; ++p)
      Sample(policy, 0, p, false);
    for (int i = 0; i < 3; ++i)
      policy.Observe(0, 0, 4, true, EecnJointPolicy::Verify);
    policy.Observe(1000, 0, 4, true, EecnJointPolicy::Verify, 1, 1);
    policy.Observe(2000, 0, 4, true, EecnJointPolicy::Verify, 1, 1);
    for (unsigned p = 1; p < 4; ++p)
      Sample(policy, end, p, false);
    auto result = policy.Observe(end, 0, 4, true, EecnJointPolicy::Verify, 1, 1);
    assert(result.strongCut == (end >= 64000 && end <= 256000));
    if (end > 256000)
      assert(result.started && result.generation == 2 && result.postSamples == 0);
  }
  // Falling post-migration rate and loss of alternatives both veto escalation.
  for (bool spread : {true, false})
  {
    EecnJointPolicy policy;
    for (unsigned p = 1; p < 4; ++p)
      Sample(policy, 0, p, false);
    for (int i = 0; i < 3; ++i)
      policy.Observe(0, 0, 4, true, EecnJointPolicy::Verify);
    policy.Observe(1000, 0, 4, spread, EecnJointPolicy::Verify, 1, 1);
    policy.Observe(2000, 0, 4, true, EecnJointPolicy::Verify, 1, 1);
    if (spread)
      for (unsigned p = 1; p < 4; ++p)
        policy.Observe(3000, p, 4, true, EecnJointPolicy::Verify, 1, 1);
    auto result = policy.Observe(64000, 0, 4, true, EecnJointPolicy::Verify, 1, 1);
    assert(!result.strongCut && result.newWeight == 4);
    assert(result.Scale(EecnJointPolicy::Verify, .25) == (spread ? 1.0 : .25));
  }
  // Three CE arrivals spanning one cooldown are sufficient only while
  // alternative paths are fresh. Check the two inclusive time boundaries.
  for (uint64_t span : {63999, 64000, 256000, 256001})
  {
    EecnJointPolicy test;
    test.Observe(0, 0, 4, true, EecnJointPolicy::Duration);
    test.Observe(span / 2, 0, 4, true, EecnJointPolicy::Duration);
    for (unsigned path = 1; path < 4; ++path)
      Sample(test, span, path, false);
    const auto d = test.Observe(span, 0, 4, true, EecnJointPolicy::Duration);
    assert(d.strongCut == (span >= 64000 && span <= 256000));
    assert(d.newWeight == (span > 256000 ? 8 : span < 64000 ? 4 : 1));
    assert(d.Scale(EecnJointPolicy::Duration, 0.25) == (span <= 256000 ? 0.25 : 1.0));
  }
  EecnJointPolicy interrupted;
  interrupted.Observe(0, 0, 4, true, EecnJointPolicy::Duration);
  interrupted.Observe(50000, 0, 4, false, EecnJointPolicy::Duration);
  for (unsigned path = 1; path < 4; ++path)
    Sample(interrupted, 60000, path, false);
  const auto mixed = interrupted.Observe(100000, 0, 4, true, EecnJointPolicy::Duration);
  assert(mixed.eligible && !mixed.strongCut && mixed.newWeight == 4);
  // The same mixed triplet now tests the added value of CE continuity.
  for (auto mode : {EecnJointPolicy::Span, EecnJointPolicy::Duration, EecnJointPolicy::Gated})
  {
    EecnJointPolicy policy;
    policy.Observe(0, 0, 4, true, mode);
    policy.Observe(32000, 0, 4, false, mode);
    for (unsigned p = 1; p < 4; ++p)
      Sample(policy, 63000, p, false);
    const auto d = policy.Observe(64000, 0, 4, true, mode);
    assert(d.opportunity && d.triple && !d.threeCe && d.spaced);
    assert(d.strongCut == (mode == EecnJointPolicy::Span));
    assert(d.Scale(mode, .25) == .25);
  }
  // All three trials see the same nine ACKs. Only the temporal sample
  // indices change. The full-rate spatial gate, CE ratio and scale stay put.
  for (uint32_t stride : {1, 2, 4})
  {
    EecnJointPolicy policy;
    for (unsigned i = 0; i < 8; ++i)
      policy.Observe(i * 8000, 0, 4, i % 2 == 0, EecnJointPolicy::Duration, stride);
    for (unsigned p = 1; p < 4; ++p)
      Sample(policy, 64000, p, false);
    const auto d = policy.Observe(64000, 0, 4, true, EecnJointPolicy::Duration, stride);
    assert(d.eligible && d.hot == 1 && d.valid == 4 && d.opportunity && d.triple);
    assert(d.threeCe == (stride != 1));
    assert(d.spaced == (stride == 4) && d.strongCut == (stride == 4));
    assert(d.Scale(EecnJointPolicy::Duration, .25) == .25);
  }
  for (unsigned span : {256000, 256001})
  {
    EecnJointPolicy policy;
    for (unsigned i = 0; i < 4; ++i)
      policy.Observe(i * 64000, 0, 4, true, EecnJointPolicy::Span, 2);
    for (unsigned p = 1; p < 4; ++p)
      Sample(policy, span, p, false);
    const auto d = policy.Observe(span, 0, 4, true, EecnJointPolicy::Span, 2);
    assert(d.opportunity && d.triple == (span == 256000) && d.strongCut == d.triple);
    // A gap invalidates both spatial and temporal history.
    for (unsigned p = 1; p < 4; ++p)
      Sample(policy, 600000, p, false);
    for (unsigned i = 0; i < 2; ++i)
      policy.Observe(600000 + i, 0, 4, true, EecnJointPolicy::Span, 2);
    const auto early = policy.Observe(600002, 0, 4, true, EecnJointPolicy::Span, 2);
    assert(early.opportunity && !early.triple && !early.strongCut);
  }
  // Hold the routing gate and DCQCN multiplier fixed. A run of three CE
  // samples on this path, not on the entire QP, selects the larger step.
  for (auto mode : {EecnJointPolicy::Gated, EecnJointPolicy::Hard, EecnJointPolicy::Persistent})
  {
    for (bool firstMarked : {false, true})
    {
      EecnJointPolicy policy;
      for (unsigned path = 1; path < 4; ++path)
        Sample(policy, 0, path, false);
      policy.Observe(1, 0, 4, firstMarked, mode);
      policy.Observe(2, 0, 4, true, mode);
      policy.Observe(3, 2, 4, false, mode);
      const auto d = policy.Observe(4, 0, 4, true, mode);
      const bool strong = mode == EecnJointPolicy::Hard ||
                          (mode == EecnJointPolicy::Persistent && firstMarked);
      assert(d.eligible && d.strongCut == strong);
      assert(d.Scale(mode, 0.25) == 0.25);
      assert(d.newWeight == (strong ? 1 : 4));
      const auto next = policy.Observe(5, 0, 4, true, mode);
      assert(!next.strongCut && next.newWeight == d.newWeight);
      assert(next.Scale(mode, 0.25) == (strong ? 1.0 : 0.25));
    }
  }
  EecnJointPolicy stale;
  for (int t = 0; t < 3; ++t)
    assert(!stale.Observe(t, 0, 4, true, EecnJointPolicy::Persistent).strongCut);
  for (unsigned path = 1; path < 4; ++path)
    Sample(stale, 300000, path, false);
  stale.Observe(300001, 0, 4, false, EecnJointPolicy::Persistent);
  stale.Observe(300002, 0, 4, true, EecnJointPolicy::Persistent);
  assert(stale.Observe(300003, 0, 4, true, EecnJointPolicy::Persistent).newWeight == 4);
  // A fixed reduction needs no path history. Gate and adaptive both start closed.
  const EecnJointPolicy::Decision empty;
  assert(empty.Scale(EecnJointPolicy::Fixed, 0.5) == 0.5);
  assert(empty.Scale(EecnJointPolicy::Gated, 0.5) == 1.0);
  assert(empty.Scale(EecnJointPolicy::Adaptive, 0.5) == 1.0);
  EecnJointPolicy local;
  assert(local.SelectPath(0, 1) == 0);
  // Each path has three real ACKs but less than three exponentially weighted samples.
  for (uint64_t time : {0, 100000, 200000})
  {
    for (unsigned path = 1; path < 4; ++path)
      local.Observe(time, path, 4, false);
    const auto d = local.Observe(time, 0, 4, true);
    if (time < 200000)
      assert(d.newWeight == 8 && d.decreaseScale == 1.0);
    else
    {
      assert(d.valid == 4 && d.hot == 1);
      assert(d.oldWeight == 8 && d.newWeight == 4 && d.decreaseScale == 0.25);
    }
  }
  std::array<unsigned, 4> counts{};
  for (unsigned i = 0; i < 28; ++i)
    ++counts.at(local.SelectPath(200001, 2) - 1);
  assert((counts == std::array<unsigned, 4>{4, 8, 8, 8}));
  const auto cooldown = local.Observe(200002, 0, 4, true);
  assert(cooldown.newWeight == 4 && cooldown.eligible);
  assert(cooldown.Scale(EecnJointPolicy::Gated, 0.75) == 0.75);
  assert(local.Observe(200003, 0, 4, false).decreaseScale == 1.0);
  assert(local.SelectPath(456004, 2) == 0);

  EecnJointPolicy sparse;
  Sample(sparse, 0, 1, false);
  const auto insufficient = Sample(sparse, 100, 0, true);
  assert(insufficient.valid == 2 && insufficient.newWeight == 8 && insufficient.decreaseScale == 1);
  assert(sparse.Observe(200, 5, 4, true).decreaseScale == 1);
  assert(sparse.Observe(300, 0, 1, true).decreaseScale == 1);
  assert(sparse.SelectPath(300, 0) == 0);

  EecnJointPolicy isolated;
  for (unsigned path = 1; path < 4; ++path)
    Sample(isolated, 0, path, false);
  isolated.Observe(0, 0, 4, false);
  isolated.Observe(1, 0, 4, false);
  const auto single = isolated.Observe(2, 0, 4, true);
  assert(single.hot == 1 && single.newWeight == 8 && single.decreaseScale == 1);
  assert(single.Scale(EecnJointPolicy::Gated, 0.25) == 1.0);
  assert(isolated.Observe(3, 0, 4, true).newWeight == 4);

  EecnJointPolicy noisy;
  for (unsigned path = 1; path < 4; ++path)
  {
    for (int ack = 0; ack < 12; ++ack)
      noisy.Observe(0, path, 4, ack == 0);
  }
  const auto noCleanPath = Sample(noisy, 100, 0, true);
  assert(noCleanPath.hot == 1 && noCleanPath.newWeight == 8 && noCleanPath.decreaseScale == 1);

  for (unsigned hot = 2; hot <= 4; ++hot)
  {
    EecnJointPolicy policy;
    for (unsigned path = 1; path < 4; ++path)
      Sample(policy, 0, path, path < hot);
    const auto d = Sample(policy, 10, 0, true);
    assert(d.valid == 4 && d.hot == hot);
    assert(d.decreaseScale == (hot == 2 ? 0.625 : 1.0));
    for (double scale : {0.25, 0.50, 0.75, 1.0})
    {
      assert(d.Scale(EecnJointPolicy::RoutingOnly, scale) == 1.0);
      assert(d.Scale(EecnJointPolicy::Fixed, scale) == scale);
      assert(d.Scale(EecnJointPolicy::Gated, scale) == (hot == 2 ? scale : 1.0));
      assert(d.Scale(EecnJointPolicy::Adaptive, scale) == d.decreaseScale);
    }
    assert(d.newWeight == (hot == 2 ? 6 : 8));
  }

  EecnJointPolicy persistent;
  for (uint64_t now : {0, 64000, 128000})
  {
    for (unsigned path = 1; path < 4; ++path)
      Sample(persistent, now, path, false);
    Sample(persistent, now, 0, true);
  }
  const auto floor = persistent.Observe(128001, 0, 4, true);
  assert(floor.newWeight == 1 && floor.decreaseScale == 1);
  for (int i = 0; i < 100; ++i)
    persistent.Observe(192002, 0, 4, false);
  assert(persistent.Observe(192003, 0, 4, false).newWeight == 2);
}
