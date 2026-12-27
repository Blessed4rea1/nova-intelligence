"""Example requests for the task router, all made up.

HANDWRITTEN  realistic requests. Nothing trains on them, tunes on them or chooses
             a configuration with them. They only measure the result.
CLEAR        obvious requests a new configuration must never get wrong.
PHRASES      patterns that generate the training and tuning requests. Training,
             tuning and checking each use different patterns and things.
"""
import random

HANDWRITTEN = {
    "coder": """
        i need a python function that turns celsius into fahrenheit
        Could you make this loop stop when it finds the first match?
        Print the results as a neat table instead of raw tuples
        Swap the for loop for a list comprehension
        put a try/except around the file reading part
        Write something that renames all the photos in a folder by date
        Change get_user so it returns None instead of raising
        I want a decorator that retries three times
        let the user pass the folder name on the command line
        Give me code to read a CSV and print the average of the second column
        Split this function into two smaller ones
        Add type hints here
        how about a little program that picks a random lunch place
        Make the constructor accept an optional logger
        This needs to run on Python 3.9, adjust the syntax
        turn this into a class
        Sort the dictionary by value, highest first
        generate unique ids for each order
        Replace the global variable with a parameter
        Write unit tests for the parser
        Implement binary search
        please get rid of the duplicate code in these two methods
        Need a query that finds customers with no orders
        Make the timeout configurable
        parse the date out of these filenames""",
    # Something the user already has goes wrong, and they want it to work. Asking
    # only whether code is right goes to the reviewer, and new behaviour to the coder.
    "debugger": """
        my script crashes with a KeyError, please sort it out
        the regex doesn't match phone numbers with spaces, fix it
        I keep getting "list index out of range" and I don't know why
        This used to work yesterday and now it just hangs
        TypeError: unsupported operand type(s) for +: 'int' and 'str'
        why does my loop never end
        The total comes out as zero every time, what's going on?
        It says module not found when I start it
        my function returns None instead of the list
        Can you work out why the tests fail on Windows only?
        The program exits straight away without printing anything
        help, I'm getting a traceback from line 42
        Track down the cause of this memory error
        The date is always one day out, please correct it
        Nothing happens when I click the save button in my app
        getting a recursion error with big inputs
        My query returns the same row twice and it shouldn't
        this won't compile
        Find out why the login keeps timing out and repair it
        UnicodeDecodeError when I open the file, any idea?
        The counter skips every second item
        I changed one line and now everything is broken
        The sort puts 10 before 9, make it behave
        AttributeError: 'NoneType' object has no attribute 'get'
        Stop it from crashing when the file is empty""",
    "analyst": """
        Which month had the highest sales?
        What's the average age in this table?
        how many orders came from Leeds
        Add up the third column for me
        Did we spend more on travel or on food?
        what does this data tell us
        Compare the first quarter with the second
        Is there a trend in these visitor numbers?
        According to the report, why did profits fall?
        Which of these suppliers is the cheapest overall?
        find the biggest outlier in the readings
        What percentage of people answered yes?
        Rank the branches by revenue
        How much did attendance drop between May and June?
        Which student has the lowest mark?
        when does the contract below say the notice period ends
        What are the main findings of the survey?
        total cost per department please
        How many rows have no postcode?
        Look at my bank statement and tell me where the money goes
        What was the median delivery time?
        Does the text say who approved the budget?
        break the figures down by region
        Are weekday sales better than weekend sales?
        Pull the key numbers out of this spreadsheet""",
    "reviewer": """
        Does this function do what the docstring says?
        Is my login code secure?
        anything wrong with this query?
        Can you see why someone might complain about this pull request?
        Take a look at my function before I merge it
        I think there's an off by one somewhere, can you confirm?
        would this break if the list is empty
        Tell me if this handles negative numbers properly
        Have I missed any edge cases in this method?
        please give me a code review
        Are there any security holes in this script
        double check my sorting algorithm
        Will this leak memory or leave the file open?
        what bugs can you find here
        Is it safe to pass user input to this function?
        Look through my changes and point out errors
        Do you think this SQL could be injected?
        did I get the condition the wrong way round?
        Rate the quality of this class and list its problems
        Could two threads break this?
        Which line is the faulty one?
        Is this implementation correct?
        see if there are mistakes in my recursion
        Inspect this module for vulnerabilities
        I'd like a second pair of eyes on this code""",
    "writer": """
        Write a thank you note to my supervisor
        this paragraph is too long, cut it in half
        Fix the grammar in my cover letter
        Give me three subject lines for a newsletter
        Can you make this email sound less angry?
        I need a short bio for my portfolio
        Summarise the meeting notes below
        Put this into plain English
        write a caption for a photo of the team
        Reword the second sentence so it's clearer
        Turn my bullet points into a proper paragraph
        Draft an apology to a customer whose order was late
        proofread my abstract please
        Write the introduction for my dissertation
        What's a more professional way to say "I messed up"? Rewrite it for me
        help me reply to this landlord message
        Condense this article to 100 words
        Compose a birthday message for my aunt
        make a product description for a wooden desk lamp
        Check my essay for spelling mistakes
        Write an invitation to our open day
        Come up with a slogan for a bakery
        Edit this blog post so it flows better
        Convert these notes into a one page report
        Draft a complaint about a broken washing machine""",
    "assistant": """
        good morning
        What's the capital of Portugal?
        How long should I boil an egg?
        what did I tell you about my exam last week
        Recommend a good film for tonight
        I'm feeling a bit stressed today
        What time is it in Tokyo?
        Can you explain how vaccines work?
        remember that my sister's birthday is in May
        Which is bigger, Jupiter or Saturn?
        How do I get a coffee stain out of a shirt
        What should I pack for a weekend in Wales?
        tell me something interesting about octopuses
        Who won the world cup in 1998?
        What do you know about me?
        Is it better to rent or buy?
        how are you doing
        Give me ideas for a cheap dinner
        What's 15 percent of 240?
        Explain the difference between RAM and storage
        Help me plan my revision for next month
        thanks, that's all for now
        Why is the sky blue?
        How far is Leeds from London?
        What are some good hobbies to do indoors?""",
}
# Too vague to send anywhere: the right behaviour is to ask.
UNCLEAR = """
    can you help me with this
    fix this
    please check this for me
    make it better
    what do you think
    do the same again
    this one too please
    have a look
    is this ok?
    improve this
    I need this done by Friday
    change it back"""

CLEAR = {
    "coder": """
        Write a function that adds two numbers
        Create a program that sorts names
        Rename the variable x to price in this code
        Add a parameter to this function
        Refactor this class
        Write a Python script that reads a file
        Implement a stack class in Python
        Write code to rename files""",
    "debugger": """
        Fix the bug in this Python script
        Debug this code and fix the error
        My program crashes when I run it
        I get a TypeError in this function
        Why does this script throw an exception?
        This code gives the wrong result, fix it
        Repair this broken function
        My script stopped working""",
    "analyst": """
        Which product sold the most in this table?
        What is the total of this column?
        Calculate the average of these numbers
        Analyse this data
        What does this spreadsheet show?
        Which region has the lowest sales?
        How many customers are in this table?
        What are the trends in these figures?""",
    "reviewer": """
        Review this code
        Find bugs in this function
        Check this code for mistakes
        Is this code correct?
        Review my pull request
        Is there a security problem in this code?
        Are there any errors in this function?
        What is wrong with this code?""",
    "writer": """
        Write an email to my manager
        Summarise this article
        Correct the spelling in this letter
        Rewrite this paragraph in a formal tone
        Draft a letter to the council
        Proofread this essay
        Shorten this text
        Write a blog post about gardening""",
    "assistant": """
        Hello
        What is the weather like today?
        Tell me a joke
        How do I cook rice?
        What is the capital of France?
        Remember that I like tea
        What can you do?
        Recommend a book""",
}

CODE = ("this function", "my script", "the code below", "this Python file", "the login function",
        "this class", "my sorting code", "the search method", "this SQL query", "the parser",
        "this loop", "the payment module", "my API client", "this recursive function",
        "the upload handler", "these unit tests")
ERRORS = ("a KeyError", "a syntax error", "an IndexError", "a TypeError", "a stack trace",
          "an import error", "a ValueError", "a segmentation fault", "a timeout error",
          "an AttributeError", "a NameError", "an encoding error", "a permission error",
          "a ZeroDivisionError", "an assertion error", "a connection error")
DATA = ("this table", "the sales data", "this spreadsheet", "the survey results",
        "these figures", "the CSV below", "my expenses", "the monthly numbers",
        "this data", "the attendance list", "these results", "the price list",
        "the budget sheet", "these measurements", "the order history", "the statistics below")
GROUPS = ("product", "month", "region", "customer", "shop", "team", "day", "department",
          "country", "category", "supplier", "year", "store", "week", "city", "employee")
TASKS = ("adds up a list of prices", "reads a JSON file", "counts the words in a string",
         "removes duplicates from a list", "downloads a web page", "checks if a number is prime",
         "merges two dictionaries", "converts dates to ISO format", "finds the longest line",
         "saves settings to a file", "validates an email address", "groups orders by customer")
TEXT = ("this email", "my essay", "this paragraph", "the report below", "my cover letter",
        "this article", "these notes", "the announcement", "my speech", "this blog post",
        "the product description", "this letter", "my personal statement", "the press release",
        "this message", "the introduction")
PEOPLE = ("my manager", "a customer", "the council", "my landlord", "our team", "a supplier",
          "my tutor", "the school", "a new colleague", "my neighbour", "the bank", "a client")
THINGS = ("the moon", "black holes", "Italy", "sourdough bread", "jazz", "the Romans",
          "inflation", "electric cars", "sleep", "football", "volcanoes", "green tea",
          "running shoes", "the French Revolution", "house plants", "chess")

# {0} is filled from the list beside it. Order matters: see _share.
PHRASES = {
    "coder": [
        ("write a function that {0}", TASKS), ("extend {0} with a new option", CODE),
        ("write a Python script that {0}", TASKS), ("add error handling to {0}", CODE),
        ("rename the variables in {0}", CODE), ("refactor {0}", CODE),
        ("write a class that {0}", TASKS), ("make {0} faster", CODE),
        ("add a parameter to {0}", CODE), ("I need code that {0}", TASKS),
        ("change {0} so it returns a list", CODE), ("implement a method that {0}", TASKS),
        ("add a docstring to {0}", CODE), ("add logging to {0}", CODE),
        ("convert {0} to use async", CODE), ("create a small program that {0}", TASKS),
        ("replace the loop in {0}", CODE), ("write tests for {0}", CODE),
        ("update {0} to accept a string", CODE), ("build a command line tool that {0}", TASKS),
        ("remove the unused imports from {0}", CODE), ("make {0} return None on failure", CODE),
        ("give me a one line expression that {0}", TASKS),
        ("split {0} into smaller parts", CODE),
        ("write some code that {0}", TASKS), ("add comments to {0}", CODE),
        ("move the settings out of {0}", CODE), ("I want a function that {0}", TASKS),
        ("rewrite {0} using a dictionary", CODE), ("make a module that {0}", TASKS),
        ("simplify the code in {0}", CODE), ("add a default value in {0}", CODE),
        ("write a loop that {0}", TASKS), ("add a check for empty input to {0}", CODE),
        ("translate {0} from JavaScript to Python", CODE),
        ("how would I write a script that {0}?", TASKS)],
    "debugger": [
        ("fix the bug in {0}", CODE), ("{0} throws an exception, please fix it", CODE),
        ("I get {0} when I run my code", ERRORS), ("debug and repair {0}", CODE),
        ("{0} crashes, make it work", CODE), ("why does {0} give the wrong answer?", CODE),
        ("{0} stopped working", CODE), ("my program fails with {0}", ERRORS),
        ("how do I get rid of {0}?", ERRORS), ("{0} never finishes, what is happening?", CODE),
        ("{0} doesn't work, find the cause and fix it", CODE), ("{0} is broken", CODE),
        ("I keep seeing {0}", ERRORS), ("repair {0}", CODE),
        ("{0} returns the wrong value", CODE), ("the app stops with {0}", ERRORS),
        ("why am I getting {0}?", ERRORS), ("{0} freezes when it starts", CODE),
        ("{0} prints nothing when it should print a result", CODE),
        ("solve {0} in my script", ERRORS), ("{0} fails every time I run it", CODE),
        ("what causes {0} here?", ERRORS), ("troubleshoot {0}", CODE),
        ("{0} raises an error", CODE),
        ("there is {0} and I can't tell why", ERRORS), ("get {0} working again", CODE),
        ("{0} worked before but not any more", CODE), ("I'm stuck on {0}", ERRORS),
        ("{0} gives different results each time", CODE), ("it ends with {0}", ERRORS),
        ("nothing comes out of {0}", CODE), ("find what is causing {0}", ERRORS),
        ("{0} gets stuck half way", CODE), ("{0} shows up when I start the program", ERRORS),
        ("{0} should return ten but returns nine", CODE), ("fix {0} for me", ERRORS)],
    "analyst": [
        ("analyse {0}", DATA), ("which {0} has the highest total?", GROUPS),
        ("what is the average in {0}?", DATA), ("which {0} did best?", GROUPS),
        ("how many entries are in {0}?", DATA), ("what is the total of {0}?", DATA),
        ("which {0} has the lowest value?", GROUPS), ("what trends are there in {0}?", DATA),
        ("what does {0} show?", DATA), ("give me the totals by {0}", GROUPS),
        ("compare the results for each {0}", GROUPS), ("find the highest number in {0}", DATA),
        ("add up {0}", DATA), ("how much did sales change per {0}?", GROUPS),
        ("what percentage does each {0} make up?", GROUPS), ("what can we learn from {0}?", DATA),
        ("according to {0}, what happened?", DATA), ("which {0} grew the most?", GROUPS),
        ("sort out which {0} costs the most", GROUPS), ("calculate the sum of {0}", DATA),
        ("what are the main findings in {0}?", DATA), ("is there a pattern in {0}?", DATA),
        ("answer a question about {0}", DATA), ("how many sales came from each {0}?", GROUPS),
        ("list every {0} from highest to lowest", GROUPS), ("count the rows in {0}", DATA),
        ("what is the lowest value in {0}?", DATA), ("work out the total per {0}", GROUPS),
        ("is one {0} doing better than the others?", GROUPS),
        ("are there any unusual values in {0}?", DATA), ("how has {0} changed over time?", DATA),
        ("which {0} is above average?", GROUPS), ("look at {0} and tell me what stands out", DATA),
        ("what does {0} say about costs?", DATA), ("find the date mentioned in {0}", DATA),
        ("what is the difference between each {0}?", GROUPS)],
    "reviewer": [
        ("review {0}", CODE), ("find the bugs in {0}", CODE), ("is {0} correct?", CODE),
        ("check {0} for mistakes", CODE), ("is there anything wrong with {0}?", CODE),
        ("are there security problems in {0}?", CODE), ("does {0} work for an empty list?", CODE),
        ("what is wrong with {0}?", CODE), ("look over {0} and tell me the problems", CODE),
        ("could {0} crash?", CODE), ("is it safe to use {0}?", CODE),
        ("do a code review of {0}", CODE), ("did I make an error in {0}?", CODE),
        ("which line in {0} is wrong?", CODE), ("check whether {0} handles negative numbers", CODE),
        ("inspect {0} for vulnerabilities", CODE), ("have I missed an edge case in {0}?", CODE),
        ("tell me if {0} is right", CODE), ("spot any errors in {0}", CODE),
        ("double check {0} before I merge", CODE), ("will {0} fail with bad input?", CODE),
        ("give me feedback on {0}", CODE), ("can you see a problem in {0}?", CODE),
        ("audit {0}", CODE), ("does {0} look right to you?", CODE),
        ("would you approve {0}?", CODE), ("is {0} good enough to release?", CODE),
        ("are there mistakes in {0}?", CODE), ("critique {0}", CODE),
        ("what could go wrong with {0}?", CODE), ("does {0} follow good practice?", CODE),
        ("can {0} be attacked?", CODE), ("point out the weak spots in {0}", CODE),
        ("does {0} do what it should?", CODE), ("have a look at {0} for bugs", CODE),
        ("is the logic in {0} sound?", CODE)],
    "writer": [
        ("write an email to {0}", PEOPLE), ("summarise {0}", TEXT),
        ("correct the spelling in {0}", TEXT), ("rewrite {0} in a formal tone", TEXT),
        ("draft a letter to {0}", PEOPLE), ("proofread {0}", TEXT), ("shorten {0}", TEXT),
        ("write a short article about {0}", THINGS), ("make {0} sound friendlier", TEXT),
        ("turn {0} into bullet points", TEXT), ("write a polite reply to {0}", PEOPLE),
        ("fix the grammar in {0}", TEXT), ("write a thank you message to {0}", PEOPLE),
        ("improve the wording of {0}", TEXT), ("cut {0} down to 100 words", TEXT),
        ("write a social media post about {0}", THINGS), ("give {0} a better title", TEXT),
        ("draft an invitation for {0}", PEOPLE), ("reword {0} in plain English", TEXT),
        ("write an apology to {0}", PEOPLE), ("edit {0} so it reads better", TEXT),
        ("compose a complaint to {0}", PEOPLE), ("write an introduction for {0}", TEXT),
        ("condense {0} into one sentence", TEXT),
        ("write a letter to {0}", PEOPLE), ("make {0} more persuasive", TEXT),
        ("write a paragraph about {0}", THINGS), ("check the punctuation in {0}", TEXT),
        ("write a message asking {0} for help", PEOPLE), ("finish {0} for me", TEXT),
        ("write a headline about {0}", THINGS), ("tidy up {0}", TEXT),
        ("write a reminder to {0}", PEOPLE), ("make {0} sound more professional", TEXT),
        ("write a short story about {0}", THINGS), ("simplify the language in {0}", TEXT)],
    "assistant": [
        ("tell me about {0}", THINGS), ("what is the history of {0}?", THINGS),
        ("how are you today? I was reading about {0}", THINGS),
        ("remember that I like {0}", THINGS), ("what do you think of {0}?", THINGS),
        ("explain {0} to me", THINGS), ("what's the weather like today?", None),
        ("recommend something about {0}", THINGS), ("how much does {0} cost?", THINGS),
        ("what did we say about {0} yesterday?", THINGS), ("good evening", None),
        ("where can I learn about {0}?", THINGS), ("tell me a joke about {0}", THINGS),
        ("why do people like {0}?", THINGS), ("hello, what can you do?", None),
        ("how do I cook dinner for four?", None), ("who discovered {0}?", THINGS),
        ("what time should I get up tomorrow?", None), ("when did {0} start?", THINGS),
        ("is {0} good for me?", THINGS), ("thanks, that was helpful", None),
        ("help me plan a day out", None), ("give me a fun fact about {0}", THINGS),
        ("how old is {0}?", THINGS),
        ("do you like {0}?", THINGS), ("what is {0}?", THINGS), ("good night", None),
        ("where does {0} come from?", THINGS), ("I want to talk about {0}", THINGS),
        ("what should I do this weekend?", None), ("forget what I said about {0}", THINGS),
        ("what is the best thing about {0}?", THINGS), ("how do I clean my kitchen?", None),
        ("give me some advice about {0}", THINGS), ("how does {0} work?", THINGS),
        ("which is better, {0} or something else?", THINGS)],
}
AGENTS = tuple(PHRASES)
OPENERS = ("", "", "", "please ", "can you ", "could you ", "hi, ", "hey ", "I'd like you to ")
CLOSERS = ("", "", "", " please", " thanks", " when you can", " today")


def _share(items, split):
    """Half of the items for training, a quarter each for tuning and checking."""
    wanted = {"train": (0, 2), "dev": (1,), "check": (3,)}[split]
    return [item for i, item in enumerate(items) if i % 4 in wanted]


def generate(n, seed, split):
    rng, cases = random.Random(seed), []
    for i in range(n):
        label = AGENTS[i % len(AGENTS)]
        pattern, things = rng.choice(_share(PHRASES[label], split))
        text = pattern.format(rng.choice(_share(things, split)) if things else "")
        text = rng.choice(OPENERS) + text + rng.choice(CLOSERS)
        if rng.random() < 0.5:
            text = text[0].upper() + text[1:]
        cases.append({"id": "{}-{}".format(seed, i), "text": text, "label": label})
    return cases


def _listed(groups, name):
    return [{"id": "{}-{}-{}".format(name, label, i), "text": line.strip(), "label": label}
            for label, text in groups.items()
            for i, line in enumerate(text.strip().splitlines())]


class RoutingData:
    """What CIE uses to tune and check the router. Same shape as InquiryData."""

    @staticmethod
    def train():
        return generate(1200, 11, "train") + _listed(CLEAR, "clear")

    @classmethod
    def everything(cls):
        """For the router in use. CIE needs to hold patterns back to choose settings,
        but once they are chosen the router can learn from all of them."""
        return cls.train() + generate(600, 22, "dev") + generate(600, 33, "check")

    @staticmethod
    def dev():
        return generate(450, 22, "dev")

    @staticmethod
    def golden():
        return _listed(CLEAR, "clear")

    @staticmethod
    def benchmark(n):
        """The handwritten requests, however many are asked for."""
        return _listed(HANDWRITTEN, "handwritten")

    @staticmethod
    def live(n, cycle):
        return generate(n, 7000 + cycle, "check")

    @staticmethod
    def fresh(n, seed):
        return generate(n, seed, "check")
