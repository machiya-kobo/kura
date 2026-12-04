---
title: Lantern festival kit
created: 2026-09-20
status: ready
priority: normal
project: lantern-festival-kit
summary: "Ten festival-size lanterns as a repeatable kit"
next: "Cut the first ten caps"
stream: Lanterns
goal: Festival kit by spring
due: 2027-03-01
dependsOn:
  - "[[Lantern]]"
tags:
  - type/project
  - area/projects
  - area/crafts
  - topic/craft
---

# Lantern festival kit

Once [[Lantern]] works, scale it: ten lanterns, one pattern. Folding notes: [[Chochin folding]].

## The build, one lantern at a time

```mermaid
flowchart LR
    A(["Order bamboo"]) --> B["Split and plane<br/><i>16 ribs per lantern</i>"]
    B --> C["Soak and bend<br/><i>the spiral jig</i>"]
    C --> D["Dry overnight<br/><i>on the rack</i>"]
    D --> E["Cut the caps<br/><i>top and bottom</i>"]
    E --> F["Paste the washi<br/><i>one panel per turn</i>"]
    F --> G["Fold test<br/><i>flat and back</i>"]
    G --> H{"Holds its shape?"}
    H -- yes --> I["Fit the LED insert"]
    H -- no --> C
    I --> J(["Pack for the festival"])
```
