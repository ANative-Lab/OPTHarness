import os
from math_harness import Harness

# Create a runnable instance from the installed wheel.
harness = Harness(model=os.environ["OPTHARNESS_TARGET_MODEL"])

# Give that instance a task.
result = harness.run("What is 12 multiplied by 3? Return only the number.")
if result.error:
    raise RuntimeError(result.error)

print(result.answer)
