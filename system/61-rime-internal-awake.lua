-- Keep the HP analog input ready between dictations. No capture client or loopback.
table.insert(alsa_monitor.rules, {
  matches = { { { "node.name", "equals", "@NODE@" } } },
  apply_properties = { ["session.suspend-timeout-seconds"] = 0 },
})
