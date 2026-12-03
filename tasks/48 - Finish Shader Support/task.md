## Task
Finish Shader Support

### Description
This task will not be marked finished until everything shader and shader-adjacent is complete and importable from SyntyForest project.
Past tasks were not finished but became too unweildy, so those may be referenced by all and appropriate roles may still write to them if appropriate. But otherwise, they are archived. - Director.
 - These are tasks: 44, 45, and 47
 
Now, according to past research, .shader files in unity are custom and can't be imported 1-1. BUT, luckily for us, the shaders in SyntyForest are solving common use-cases. Namely, it's a water shader and a breeze foliage shader. So, let's build a library where, given matching heuristics (similar to how we handle water body detection) we can say "that's a wind shader!" and then just replace the custom unity .shader file w our sbox alternative.

As for the other half of this story, THOSE shader logic CAN be translated 1-1 (again, according to past research) and it seems that this work is also unfinished.

SO, these 2 things, being done, represent this task being done. 

I recommend sub-tasks generated where appropriate, like "48.1 - Custom Shader Hueristics Detection". - Director.

### Work Review


## Clarification Q&A


## Relevant History


## Stylistic Task Notes:
References to variables like X and Y automatically imply that these are to be exposed properties for developer tweaking.
When programming, portability and DRY are a priority.

## Post-Task Follow Ups
