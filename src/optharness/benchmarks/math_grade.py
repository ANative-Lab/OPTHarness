"""Bounded Math-Verify worker, isolated from FastAPI/thread signal handlers."""
import contextlib
import json
import re
import sys


def final_box(text):
    matches=list(re.finditer(r'\\(?:boxed|fbox)\s*',text))
    if not matches:return None
    match=matches[-1]
    if match.end()>=len(text):return ''
    if text[match.end()]!='{':
        return text[match.end():].split('$',1)[0].strip()
    depth=1
    for i in range(match.end()+1,len(text)):
        if text[i]=='{':depth+=1
        elif text[i]=='}':
            depth-=1
            if depth==0:return text[match.end()+1:i]
    return ''


def normalize_answer(text,version=3):
    """One final-answer line; formatting normalization never consults the gold."""
    import unicodedata
    if version>=3:
        # Compatibility normalization would turn 3² into 32. Preserve the
        # mathematical meaning before canonical Unicode normalization.
        superscripts=str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻','0123456789+-')
        text=re.sub(r'[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+',lambda m:'^{'+m[0].translate(superscripts)+'}',text)
        fractions={'½':(1,2),'⅓':(1,3),'⅔':(2,3),'¼':(1,4),'¾':(3,4),'⅕':(1,5),'⅖':(2,5),'⅗':(3,5),'⅘':(4,5),'⅙':(1,6),'⅚':(5,6),'⅛':(1,8),'⅜':(3,8),'⅝':(5,8),'⅞':(7,8)}
        for symbol,(a,b) in fractions.items():text=text.replace(symbol,r'\frac{'+str(a)+'}{'+str(b)+'}')
        text=unicodedata.normalize('NFC',text).strip()
    else:text=unicodedata.normalize('NFKC',text).strip()
    lines=[line.strip() for line in text.splitlines() if line.strip()]
    text=lines[0] if lines else ''
    text=re.sub(r"^(?:the\s+)?(?:final\s+)?answer\s*(?:is|:)\s*", '', text, flags=re.I)
    text=text.replace('**','').replace('`','').strip().strip('$').strip()
    text=text.replace('−','-').replace('–','-').replace('×',r'\times ').replace('÷',r'\div ')
    text=text.replace('π',r'\pi ').replace('∞',r'\infty ')
    text=re.sub(r'√\(([^()]*)\)',lambda m:r'\sqrt{'+m[1]+'}',text)
    text=re.sub(r'√(\d+(?:\.\d+)?|[a-zA-Z])',lambda m:r'\sqrt{'+m[1]+'}',text)
    # A narrowly defined unit suffix is presentation, not an extra expression.
    text=re.sub(r'\s+(?:(?:square|cubic)\s+)?(?:centimeters?|millimeters?|meters?|kilometers?|inches|inch|feet|foot|yards?|miles?|degrees?|radians?)[.]?$', '', text, flags=re.I)
    return text.strip()


def grade(prediction,reference,version=3):
    from math_verify import ExprExtractionConfig,LatexExtractionConfig,parse,verify
    latex=LatexExtractionConfig(boxed_match_priority=0)
    gold=final_box(reference)
    if gold is None:gold=reference
    parsed_gold=parse('$'+gold+'$',extraction_config=[latex],parsing_timeout=None)
    if not parsed_gold:raise ValueError('Unparseable MATH reference')
    predicted=final_box(prediction)
    if predicted=='':return False
    if predicted is not None:prediction='$'+(normalize_answer(predicted,version) if version>=2 else predicted)+'$'
    else:
        # The fixed final-answer harness permits unboxed LaTeX as well.
        prediction='$'+(normalize_answer(prediction,version) if version>=2 else prediction.strip().strip('$'))+'$'
    parsed_prediction=parse(prediction,extraction_config=[latex,ExprExtractionConfig()],parsing_timeout=None)
    return bool(verify(parsed_gold,parsed_prediction,timeout_seconds=None))


if __name__=='__main__':
    payload=json.load(sys.stdin)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            result=grade(payload['prediction'],payload['reference'],payload.get('version',3))
    except ValueError as exc:
        print(json.dumps({'reference_error':str(exc)}));sys.exit(2)
    except Exception:
        print(json.dumps({'correct':False}));sys.exit(0)
    print(json.dumps({'correct':result}))
