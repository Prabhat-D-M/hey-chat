"""Local English device-directed speech filter. No provider or action calls here."""
from functools import lru_cache
import re

import numpy as np

from .audio import BASE

# Small, auditable training set for the local decision boundary. Keep the two
# classes balanced. Include hard negatives that mention the same objects.
REQUESTS = """
Open my browser
Play something relaxing
Take me to the news
Find a tutorial for this
Show me the latest headlines
Could you search for hotels in Delhi
I need you to bring up my music
I'd like you to help me write an email
Tell me a story
Please give me a summary
Read this to me
Navigate to the next page
Switch to the previous app
Can you click that button
Type my name in the box
Go back one step
Zoom in a little
Can you turn down the sound
Set the screen to half brightness
How much battery do I have
What time is it in England
What day is today
Can you explain this error
Why is the sky blue
How do I install this
How would I fix the issue
What does that word mean
What's the weather tomorrow
Will it rain today
What's the difference between those
Where can I find that setting
Which one is cheaper
Who invented the telephone
When was the internet created
Write a poem about the ocean
Help me plan a trip
Translate that into English
Convert ten miles into kilometers
Calculate ten times eleven
Can you see my screen
Generate some code
Do that in a new tab
Change it to blue
Give me another option
Can you repeat the last part
Could you make it shorter
Try the other browser instead
Now go to YouTube
Scroll through this document
Point to this button
What is this icon for
What does the menu do
Who won the game last night
What's the score right now
Where is the nearest restaurant
Can you look that up
What can you do
Can you hear me
Which team won the football game
When did the war end
How tall is Mount Everest
Who was the first astronaut
What's my next step
What are my options
Is it possible to do it differently
What went wrong
Check network performance
How much memory is being used
What's the temperature of my laptop
What time is sunrise
What's the exchange rate
Look for software tutorials
Recommend a show to watch
Show your last answer again
Tell me the cause of this issue
Who are you
What day is the match
What else could I do
"""
BACKGROUND = """
Can you shut that window
Please open the front door
Please have a look at your phone
What were you saying
Can you come here
Can you give me a hand
Can you do me a favor
Please move your bag
Where are you going
Where were you last night
When are you coming home
How was your day
Are you coming over
What did you just say
What do you want for dinner
What are you watching
Who are you talking to
Can you pass me the salt
Please bring me a glass of water
Would you close the door
Turn off the stove
Go and get your shoes
Give me the remote
Tell him to call me
Did you talk to her
Do you want some coffee
Could you pick me up
Call me when you're here
I will be there tomorrow
We were discussing the weather
Let's go outside
She asked me to launch YouTube
You should check out this music
I need to get back to work
They told me about their trip
I opened my browser yesterday
He said to turn the volume up
I tried to click the button
We can watch the video together
I don't know what to do
How are the kids
Are you listening to me
How did the meeting go
Can you believe it
You know what I mean
That's a really good question
What do you think you're doing
And now for the latest news
Hello and welcome back to the channel
Today we're going to show you how
In this episode we will look at
Don't forget to subscribe
Click the link in my bio
Let me know in the comments below
Stay tuned for more
This video is sponsored by
Thank you for joining us
See you next time
I need to do some work on this computer
He was showing me how to change settings
Did you watch the game
What was her name again
I'm going to look it up later
Do you think it's nice
Could you text me when you get here
What are you doing here
Did you call me back
Will you take the dog for a walk
How is your sister
I want to check it out later
Let's do this another time
I can't get the screen to turn on
Can you hand that to me
How was the food
Can you get me another one
Play outside
I want to go home
It's on the computer
"""


class Semantics:
    """MiniLM sentence embeddings with a regularized linear classifier."""
    def __init__(self):
        import onnxruntime as rt
        from tokenizers import Tokenizer
        root = BASE / "listening"
        self.tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.tokenizer.enable_truncation(128)
        opts = rt.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.net = rt.InferenceSession(str(root / "minilm.onnx"), opts,
                                       providers=["CPUExecutionProvider"])
        # Bundle the tiny offline fit to avoid training on each activation.
        # Only the built-in examples are used. No microphone audio or history.
        head = root / "intent.npy"
        self.weight = np.load(head, allow_pickle=False) if head.is_file() else self.fit()

    def fit(self):
        examples = REQUESTS.strip().splitlines() + BACKGROUND.strip().splitlines()
        x = np.vstack([self.encode(examples[i:i+10]) for i in range(0, len(examples), 10)])
        labels = np.ones(len(examples), dtype=np.float32)
        labels[len(REQUESTS.strip().splitlines()):] = -1
        return x.T @ np.linalg.solve(x @ x.T + .25 * np.eye(len(x)), labels)

    def encode(self, texts):
        tokens = [self.tokenizer.encode(text).ids for text in texts]
        ids = np.zeros((len(tokens), max(map(len, tokens))), dtype=np.int64)
        for row, seq in enumerate(tokens):
            ids[row, :len(seq)] = seq
        mask = (ids != 0).astype(np.int64)
        out, = self.net.run(None, {"input_ids": ids, "attention_mask": mask,
                                   "token_type_ids": np.zeros_like(ids)})
        pooled = (out * mask[:, :, None]).sum(1)
        return pooled / np.maximum(1e-8, np.linalg.norm(pooled, axis=1, keepdims=True))

    def score(self, text):
        return float(self.encode([text])[0] @ self.weight)


@lru_cache(maxsize=1)
def semantics():
    return Semantics()


def normalized(text):
    return " ".join(re.findall(r"[a-z0-9']+", text.lower().replace("’", "'")))


def directed(text, *, follow_up=False, question=False, local=False, recent=False, previous=""):
    """Demand more evidence for unsolicited follow-ups than for a first turn.

    Similarity to a request is evidence, never permission to perform a tool.
    Reject quoted instructions, media artifacts and conversational fragments
    even if their individual words look like valid desktop commands.
    """
    if re.search(r"[\[\]♪♫]|\([^)]*(?:music|noise|laugh|applau|inaudible)", text, re.I):
        return False
    s = normalized(text)
    s = re.sub(r"^(?:(?:hey chat|well|okay|ok|um|uh|so|please|now) )+", "", s)
    if not s or re.search(r"\b(?:like and subscribe|subscribe to|in the comments|smash the|"
                          r"thanks? (?:you )?for watching|welcome back to|our sponsor|"
                          r"sent from my|subtitles by|this episode|my channel)\b", s):
        return False
    if re.search(r"\b(.{5,}?) (?:\1 ){1,}\1\b", s):
        return False
    if re.match(r"^(?:she|he|we|they|you|my|it|the|i) (?:said|says?|asked|told|talked|"
                r"think|heard|watched|went|opened|was|were|did|tried|should|will|am)\b", s):
        return False
    if local:
        return True
    if re.match(r"^(?:(?:can you|could you|please) )?(?:organize|organise|rename|"
                r"enable|disable|connect|disconnect|minimize|maximize|restore|move|switch|"
                r"copy|browse|focus|scroll|click|type|press|navigate|open|launch) ", s):
        if re.search(
            r"\b(?:desktop|folder|files?|downloads|documents|bluetooth|wi fi|wifi|night light|"
            r"mode|workspace|button|menu|field|search box|tab|brave|firefox|youtube|browser|"
            r"monitor|screen|brightness|volume|settings|video|link)\b", s):
            return True
    if re.match(r"^(?:i (?:need|want) to|i'll|i'm going to) .*(?:later|after|myself)\b", s):
        return False
    # A request for an unambiguous computer operation has more weight than
    # similarity to the topic of an example sentence.
    stripped = re.sub(r"^(?:(?:please|could you|can you|would you|will you|and|then) )+", "", s)
    if re.match(r"^(?:search (?:the web|for|youtube|google|github|online)|look up|"
                r"explain (?:how|why|what|this|that)|tell me (?:about|how|why)|"
                r"(?:write|draft|create) (?:a|an|some)|calculate|convert|translate|summari[sz]e|"
                r"(?:use|switch to) (?:the )?(?:other |default )?(?:browser|tab)|"
                r"(?:next|previous|pause|resume|skip) (?:the )?(?:video|song|track|music)|"
                r"press (?:enter|escape|tab|return|backspace)|(?:set|change|turn|adjust) (?:the )?"
                r"(?:volume|brightness)|(?:run|start) (?:a )?(?:speed test|timer|stopwatch))\b", stripped):
        return True
    if s in {"hey chat", "bye chat", "hello", "you", "thank you", "thanks", "okay", "oh",
             "uh", "um", "ok", "sorry", "right", "confirm action", "music", "silence"}:
        return False
    # Brief answers are only useful in the context of an actual question.
    if question and recent and re.fullmatch(
            r"(?:yes|no)(?: please)?|(?:the )?(?:first|second|third|last) one|"
            r"(?:in |use )?(?:brave|firefox|chrome)(?: browser)?|[0-9]+(?: percent)?", s):
        return True
    if follow_up and recent and re.fullmatch(
            r"(?:in |use )(?:brave|firefox|chrome)(?: instead)?|(?:do |say |try )?(?:it |that )?again|"
            r"keep going|go on|continue|go back|(?:a bit )?(?:louder|quieter|shorter|slower)|"
            r"(?:and |how about |what about )?(?:tomorrow|yesterday|next week|today)|"
            r"(?:the )?(?:first|second|third|next|other) one(?: instead)?", s):
        return True
    if re.match(r"^(?:what(?:'s| is) (?:the )?(?:weather|time|date|forecast)|what time (?:is it|is the)|"
                r"how(?:'s| is) (?:the )?weather|who (?:was|is) the (?:first|last|current|president|prime|minist|king|queen)|"
                r"how (?:high|deep|fast|tall|far|big|large|hot) (?:is|was|are) )\b", s):
        return True
    if recent and previous and re.fullmatch(
            r"(?:why did you do (?:that|it)|(?:can you )?(?:do|open|read|explain) (?:that|it)"
            r"(?: again)?|(?:actually )?(?:do it |open it )?in (?:brave|firefox|chrome)(?: instead)?)", s):
        return True
    # A brief subject substitution can be a genuine follow-up even if ASR
    # omitted "and". Only compare with a recent question's subject, never
    # with all conversation history or with arbitrary screen contents.
    if recent and follow_up and previous and len(s.split()) <= 4:
        subject = re.fullmatch(
            r"(?:what(?:'s| is)?|how|who|where|when|which) .*?\b(?:of|in|for|about) (.{2,45})",
            normalized(previous))
        if subject and not re.match(r"^(?:what|which|how|can|please|is|are|why|who)\b", s):
            replacement = s.removeprefix("and ").removesuffix(" please")
            if s.startswith("and ") or len(s.split()) <= 2:
                a, b = semantics().encode([subject[1], replacement])
                if s.startswith("and "):
                    return float(a @ b) > .35
                if float(a @ b) > .48:
                    return True
    if len(s.split()) < 2:
        return False
    direct = re.match(
        r"^(?:(?:please|could you|would you|can you|will you|i want you to|i need you to|"
        r"i'd like you to|then|and) )*(?:open|play|search|look up|find|launch|browse|go to|"
        r"navigate|scroll|click|double click|point|type|press|select|copy|paste|zoom|read|show|"
        r"move|switch|set|mute|unmute|change|reduce|increase|lower|raise|turn|pause|resume|skip|"
        r"stop|close|summari[sz]e|explain|translate|write|generate|create|compare|calculate|"
        r"convert|help|give|tell|describe|repeat|make|fix|debug|check|list|recommend|run|"
        r"take me|bring up|do that|try|teach|add|remove|send|draft|schedule|remind)\b", s)
    ask = re.match(r"^(?:what|what's|whats|when|when's|how|how's|who|who's|which|where|where's|"
                   r"why|can|could|will|would|do|did|does|is|are|was|should|has|have|am|isn't|"
                   r"i need|i want|i'd like|let's|find|weather|time|battery|volume|brightness|"
                   r"next|previous|back|forward|use|give|any)\b", s)
    if not direct and not ask and not (recent and follow_up and s.startswith("and ")):
        return False
    if recent and previous and s.startswith("and ") and len(s.split()) <= 5:
        if re.match(r"^(?:what|how|where|when|who|which)", normalized(previous)):
            # Rephrase an elliptical follow-up for local scoring only.
            s = "what about " + s[4:]
    if re.fullmatch(r"(?:scroll|swipe|page) (?:up|down|left|right)(?: a (?:little|bit))?", s):
        return True
    score = semantics().score(s)
    threshold = -.09 if direct else .08
    if follow_up:
        threshold += .04 if recent else .13
    return score >= threshold
