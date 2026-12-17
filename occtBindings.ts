// The pinned Emscripten glue generates JS functions dynamically. Use static
// closures for the synchronous embind and emval calls used by the STEP reader.
export function staticBindings(source: string) {
  const bind = "newFunc(Function,args)(...closureArgs)";
  const call = "newFunc(Function,params)(...args)";
  if (!source.includes(bind) || !source.includes(call))
    throw Error("Review updated OCCT bindings");
  return source
    .replace(
      bind,
      `function(...values) {
    if(isAsync) throw Error("Unsupported async binding");
    const dtors=[], wire=[];
    const types=argTypes.slice(isClassMethodFunc?1:2);
    if(isClassMethodFunc) values.unshift(this);
    try {
      types.forEach((type,i)=>wire.push(type.toWireType(needsDestructorStack?dtors:null,values[i])));
      const result=cppInvokerFunc(cppTargetFunc,...wire);
      if(returns) return argTypes[0].fromWireType(result);
    } finally {
      if(needsDestructorStack) runDestructors(dtors);
      else wire.forEach((v,i)=>types[i].destructorFunction?.(v));
    }
 }`,
    )
    .replace(
      call,
      `function(obj,func,destructorsRef,ptr){
    const values=types.map(type=>{
      const value=type.readValueFromPointer(ptr);
      ptr+=type.argPackAdvance;
      return value;
    });
    const result=kind===1?Reflect.construct(func,values):func.apply(obj,values);
    if(!retType.isVoid) return emval_returnValue(retType,destructorsRef,result);
 }`,
    );
}
