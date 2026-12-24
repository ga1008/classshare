using System;
using System.IO;
using System.Threading;

namespace ClassEcho {
internal static class VoiceReadProbe {
    static int Main(){
        try{
            foreach(string id in AssistantVoices.Ids){
                if(NeuralVoice.LiveBank(id))continue; // These voices do not have pre-rendered prompt packs.
                if(!NeuralVoice.Available(id) && !NeuralVoice.DownloadAsync(id,CancellationToken.None).Result)
                    throw new InvalidOperationException("No offline voice asset");
                foreach(string language in new[]{"zh","en"})
                foreach(int rate in new[]{75,100,150})
                foreach(AssistantPhrase key in Enum.GetValues(typeof(AssistantPhrase))){
                    if(key==AssistantPhrase.None || (key==AssistantPhrase.Preview && language=="en"))continue;
                    var pcm=AssistantSynthesis.Render(id,language,key.ToString(),null,rate);
                    if(pcm.Length<4000 || pcm.Length>9*32000)throw new InvalidDataException();
                    File.WriteAllBytes(String.Join("-",id,language,key.ToString(),rate.ToString())+".pcm",pcm);
                }
            }
            return 0;
        }catch(Exception e){Console.Error.WriteLine(e);return 1;}
    }
}
}
