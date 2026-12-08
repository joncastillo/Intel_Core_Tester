# Intel_Core_Tester

A small Windows tool for finding a failing core on a 13th or 14th Gen Intel
desktop CPU. It runs the same calculation on each core in turn, many times
over, and notes which cores crash, freeze or give a wrong answer.

It's meant for two things: finding a BIOS setting that makes the PC stable
again (usually slowing down or turning off the bad core), and having something
solid to show Intel if you go for a warranty replacement.

Some of these chips wear out, mostly the i7 and i9 K models. Intel says a part
of each core ages too fast at high voltage and heat, so over time the core
needs more voltage than it gets and starts making mistakes. Microcode updates
0x125, 0x129 and 0x12B stop it getting worse but can't undo the damage. Intel
added two years to the warranty, and there have been several class action
lawsuits (see Articles below).

A worn chip can pass a normal stress test, because with every core busy they
all run slower. The trouble shows up when one core runs alone at full boost. On
the i9-14900K this was written on, 15,000 all-core compiles went through
without an error, but one core at a time turned up a core failing about one
run in nine.

You need Windows 10 or 11 and Python 3.9 or newer. Nothing else to install.


## Affected Processors

The 24 desktop models Intel covers with the two-year extended warranty:

| | 13th Gen | 14th Gen |
|---|---|---|
| Core i9 | 13900KS, 13900K, 13900KF, 13900F, 13900 | 14900KS, 14900K, 14900KF, 14900F, 14900 |
| Core i7 | 13700K, 13700KF, 13790F, 13700F, 13700 | 14700K, 14700KF, 14790F, 14700F, 14700 |
| Core i5 | 13600K, 13600KF | 14600K, 14600KF |

Laptop chips and the other Core i5 models are not on Intel's list.


## Usage

Save your work first, since a faulty CPU can blue-screen. Then run:

```
python coretest.py
```

With the defaults it takes roughly an hour. If the PC crashes, log back in and
it picks up where it left off after a minute. Running the command again also
continues an unfinished test.

When it's done you get two files, in the folder it prints:

- `report.txt` says what it found and what to change in the BIOS.
- `intel-support-report.txt` is for a warranty claim. Fill in the batch (FPO)
  and serial (ATPO) numbers from the box and paste it into Intel's support
  form.

After changing something in the BIOS, run it again and the report will compare
against the last run.

Options:

- `--pcores-only` skips the E-cores in the one-core part, which is much quicker
- `--rounds N` sets the rounds of one core at a time (default 50)
- `--parallel-minutes N` sets the minutes of all cores at once (default 10, 0
  skips it)
- `--new` starts over instead of continuing an unfinished test


## Test Steps

1. Runs the job once to make sure it works.
2. Records your CPU, board, BIOS, memory speed and recent blue screens, and
   checks how fast the BIOS lets each core run.
3. Runs the job on all cores at once for 10 minutes.
4. Runs it on one core at a time, 50 rounds over every core. A core on its
   own boosts higher than when they're all busy, and that's usually where a
   worn core fails.
5. Every run should give the same result. A run fails if it crashes, hangs,
   or comes back with a different result.
6. If the PC blue-screens, log back in and it carries on. The crash counts
   against the core it was testing. A core that causes two blue screens gets
   skipped, and three in total stops the test.
7. A core is only flagged if it fails a lot more than the others.
8. Writes `report.txt` (what it found and what to change in the BIOS) and
   `intel-support-report.txt` (for a warranty claim).
9. Run it again after changing the BIOS and the report compares against the
   last run.

To test with a program you know crashes instead, use
`--workload cmd --cmd "<command>"` (see `python coretest.py run --help`). The
unit tests run with `python -m unittest test_coretest`.

This isn't affiliated with Intel. A clean run means this test found nothing,
not that the CPU is fine.


## Articles

- Tom's Hardware, Alderon Games reports a near 100% crash rate on 13th/14th Gen:
  https://www.tomshardware.com/pc-components/cpus/game-publisher-claims-100-crash-rate-with-intel-cpus-alderon-games-says-company-sells-defective-13th-and-14th-gen-chips
- PC Gamer, Alderon moves its servers to AMD:
  https://pcgamer.com/hardware/processors/dino-survival-game-developer-is-switching-all-its-servers-to-amd-which-experience-100-times-fewer-crashes-compared-to-intel-because-its-only-a-matter-of-time-before-affected-cpus-fail
- The Register, Level1Techs crash data:
  https://www.theregister.com/on-prem/2024/07/13/intel-accused-of-selling-defective-raptor-lake-cpus/1314415
- HotHardware, Level1Techs and Gamers Nexus investigations:
  https://hothardware.com/news/intel-defective-cpu-investigation
- Intel, root cause statement:
  https://community.intel.com/t5/Blogs/Tech-Innovation/Client/Intel-Core-13th-and-14th-Gen-Desktop-Instability-Root-Cause/post/1633239
- Tom's Hardware, Intel finds the root cause:
  https://www.tomshardware.com/pc-components/cpus/intel-finds-root-cause-of-cpu-crashing-and-instability-errors-prepares-new-and-final-microcode-update
- The Register, microcode 0x12B:
  https://www.theregister.com/2024/09/26/intel_0x12b_raptor_lake/
- Intel, warranty policy with the list of extended-warranty processors:
  https://www.intel.com/content/www/us/en/support/articles/000024255/processors.html
- Tom's Hardware, extended warranty details:
  https://www.tomshardware.com/pc-components/cpus/intel-releases-extended-warranty-details-for-13th-and-14th-gen-chips-list-includes-core-i5-i7-and-i9-processors
- The Register, class action filed August 2024 in San Jose:
  https://www.theregister.com/2024/08/01/intel_raptor_lake_lawsuit/
- AboutLawsuits.com, details of the August 2024 class action:
  https://www.aboutlawsuits.com/intel-raptor-lake-class-action-lawsuit-core-13th-and-14th-generation-processors-defective/
- TechSpot, class action filed November 2024:
  https://www.techspot.com/news/105470-intel-sued-over-instability-issues-raptor-lake-cpus.html
- The Register, November 2024 lawsuit over the voltage defect:
  https://www.theregister.com/on-prem/2024/11/06/intel-faces-lawsuit-over-raptor-lake-voltage-issues/422771
- OpenClassActions, consolidated case in Delaware (1:24-cv-01258):
  https://openclassactions.com/lawsuits/product-liability/intel-raptor-lake-processor-instability-class-action-lawsuit.php
